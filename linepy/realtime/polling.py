"""
Polling Manager for LINEPY

High-frequency polling alternative to LEGY Push connection.
Each chat gets its own worker thread for maximum throughput.
"""

import logging
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("linepy.realtime.polling")


class ChatWorker(threading.Thread):
    """
    Worker thread for a single chat.
    Continuously fetches events via fetchSquareChatEvents.
    """

    # How long to back off after a failed token-init attempt before trying
    # again. Without this, a persistent failure spins the loop as fast as
    # the network allows -- _init_token catches its own exceptions (so the
    # caller can keep going), which meant run()'s own except-and-sleep
    # around _fetch_once() never actually saw a token-init failure.
    RETRY_DELAY_SECONDS = 3

    def __init__(
        self,
        client,
        chat_mid: str,
        event_queue: queue.Queue,
        token_manager,
        fetch_type: int = 2,
        on_error: Optional[Callable[[str, Exception], None]] = None,
        thread_mid: Optional[str] = None,
    ):
        super().__init__(daemon=True)
        self.client = client
        self.chat_mid = chat_mid
        # thread_mid が指定されていると、通常のチャットタイムラインではなく
        # そのスレッド単体を購読する(スレッドのイベントは実機検証の結果、
        # fetchSquareChatEvents(..., threadMid=...) で別購読しないと
        # 一切流れてこないことを確認済み)。
        self.thread_mid = thread_mid
        self.event_queue = event_queue
        self.token_manager = token_manager
        self.fetch_type = fetch_type
        # Called with (chat_mid, exception) whenever a fetch fails. This is
        # the library's whole opinion on the matter: it reports the failure
        # and keeps retrying (with backoff) -- it does not decide what a
        # given failure *means* (e.g. "we got kicked, rejoin") or take any
        # recovery action itself. That call belongs to whoever is watching
        # the chat and knows the app-level context (a display name to join
        # with, whether to give up and stop watching, etc).
        self.on_error = on_error

        self._running = False

        # チャット本体とスレッドは別々に同期トークンを持つ必要があるので、
        # 永続化キーはスレッドありなら "chat_mid#thread_mid" にする
        # (token_managerのストレージは単なる文字列キーの辞書なので、
        # token_manager自体に変更は不要)。
        self._token_key = f"{chat_mid}#{thread_mid}" if thread_mid else chat_mid

        # Load sync token from storage
        self.sync_token: Optional[str] = None
        self.continuation_token: Optional[str] = None
        if token_manager:
            self.sync_token = token_manager.get_square_sync_token(self._token_key)
            self.continuation_token = token_manager.get_square_continuation_token(self._token_key)
            if self.sync_token:
                logger.debug("[%s] Loaded token from storage", self._token_key[:8])

    def run(self):
        self._running = True
        logger.info("[%s] ChatWorker started", self.chat_mid[:8])

        # Initialize token if not loaded
        if not self.sync_token:
            self._init_token()

        # Main loop
        while self._running:
            try:
                self._fetch_once()
            except Exception as e:
                # Check for rate limit (429)
                error_str = str(e).lower()
                if "429" in error_str or "too many" in error_str or "rate" in error_str:
                    logger.warning("[%s] Rate limited, sleeping 2s", self.chat_mid[:8])
                    time.sleep(2)
                else:
                    # Other errors: brief pause then continue
                    time.sleep(0.1)

        logger.info("[%s] ChatWorker stopped", self.chat_mid[:8])

    def stop(self):
        self._running = False

    def _report_error(self, exc: Exception) -> None:
        logger.warning("[%s] Failed to init token: %s", self.chat_mid[:8], exc)
        if self.on_error is None:
            return
        try:
            self.on_error(self.chat_mid, exc)
        except Exception:
            logger.exception("[%s] on_error callback raised", self.chat_mid[:8])

    def _init_token(self):
        """Fetch initial sync token (limit=1 to get latest position).

        Any failure (including "you are not a member of this chat" --
        SquareErrorCode.NOT_FOUND, e.g. after being kicked or the OC being
        rebuilt) is reported via on_error and otherwise just retried with
        backoff. This class has no opinion on rejoining, giving up, or
        anything else app-specific -- see on_error's docstring above.
        """
        try:
            res = self.client.square.fetchSquareChatEvents(
                self.chat_mid, limit=1, fetchType=self.fetch_type, threadMid=self.thread_mid
            )
            if hasattr(res, 'sync_token') and res.sync_token:
                self.sync_token = res.sync_token
                if self.token_manager:
                    self.token_manager.set_square_sync_token(self._token_key, self.sync_token)
                logger.debug("[%s] Initialized token", self._token_key[:8])
        except Exception as e:
            self._report_error(e)

    def _fetch_once(self):
        """Fetch events once and push to queue."""
        if not self.sync_token:
            self._init_token()
            if not self.sync_token and self._running:
                # Still no token -- back off instead of hammering the
                # endpoint on every loop iteration.
                time.sleep(self.RETRY_DELAY_SECONDS)
            return

        res = self.client.square.fetchSquareChatEvents(
            squareChatMid=self.chat_mid,
            syncToken=self.sync_token,
            continuationToken=self.continuation_token,
            limit=50,
            fetchType=self.fetch_type,
            threadMid=self.thread_mid,
        )

        # Update sync token
        if hasattr(res, 'sync_token') and res.sync_token:
            self.sync_token = res.sync_token
            if self.token_manager:
                self.token_manager.set_square_sync_token(self._token_key, self.sync_token)

        # Update continuation token
        if hasattr(res, 'continuation_token'):
            self.continuation_token = res.continuation_token
            if self.token_manager and res.continuation_token:
                self.token_manager.set_square_continuation_token(
                    self._token_key, res.continuation_token
                )

        # Push events to queue
        events = getattr(res, 'events', [])
        for event in events:
            # (service_type, event)
            self.event_queue.put((3, event))  # 3 = Square


class DispatchWorker(threading.Thread):
    """
    Worker thread that dispatches events to the callback.
    Pulls events from the queue and calls on_event.
    """

    def __init__(self, event_queue: queue.Queue, on_event: Callable):
        super().__init__(daemon=True)
        self.event_queue = event_queue
        self.on_event = on_event
        self._running = False

    def run(self):
        self._running = True
        logger.info("DispatchWorker started")

        while self._running:
            try:
                service_type, event = self.event_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            try:
                if self.on_event:
                    self.on_event(service_type, event)
            except Exception as e:
                logger.exception("Error in on_event callback: %s", e)
            finally:
                # Pairs with the get() above so producers can join() the
                # queue and know every event has been handled.
                self.event_queue.task_done()

        logger.info("DispatchWorker stopped")

    def stop(self):
        self._running = False


class PollingManager:
    """
    Manages high-frequency polling for Square events.

    Creates one ChatWorker thread per watched chat.
    All events are funneled through a single DispatchWorker.
    """

    def __init__(self, client):
        self.client = client
        self.token_manager = getattr(client, 'token_manager', None)

        self.watched_chats: List[str] = []
        # (chat_mid, thread_mid) のペアで管理する、スレッド単体の監視リスト。
        # 通常チャットの監視(watched_chats)とは別物 -- スレッドのイベントは
        # 実機検証の結果、fetchSquareChatEvents に threadMid を渡した専用の
        # 購読でないと一切流れてこないことを確認済み。
        self.watched_threads: List[tuple] = []
        self.on_event: Optional[Callable[[int, Any], None]] = None
        # See ChatWorker.on_error: called with (chat_mid, exception) whenever
        # a chat's fetch fails. The manager takes no action on it itself --
        # it exists so the application can decide (rejoin, stop watching,
        # alert someone, ...) with the app-level context the library
        # doesn't have (e.g. a display name to join with).
        self.on_error: Optional[Callable[[str, Exception], None]] = None
        self.fetch_type: int = 2

        self._running = False
        # キーは (chat_mid, thread_mid) タプル。通常チャット監視は
        # thread_mid=None として同じ辞書に入れる(チャット本体用ワーカーと
        # スレッド用ワーカーが同じchat_midでキー衝突しないようにするため)。
        self._workers: Dict[tuple, ChatWorker] = {}
        self._dispatcher: Optional[DispatchWorker] = None
        self._event_queue: queue.Queue = queue.Queue()

    def _new_worker(self, chat_mid: str, thread_mid: Optional[str] = None) -> ChatWorker:
        return ChatWorker(
            self.client,
            chat_mid,
            self._event_queue,
            self.token_manager,
            self.fetch_type,
            on_error=self.on_error,
            thread_mid=thread_mid,
        )

    def add_watched_chat(self, chat_mid: str):
        """Add a chat to watch list and start worker if running."""
        key = (chat_mid, None)
        logger.debug(
            "[%s] add_watched_chat called, running=%s, in_workers=%s, in_watched=%s",
            chat_mid[:8],
            self._running,
            key in self._workers,
            chat_mid in self.watched_chats,
        )

        # Add to watched list if not present
        if chat_mid not in self.watched_chats:
            self.watched_chats.append(chat_mid)

        # If running and worker doesn't exist, create one
        if self._running and key not in self._workers:
            logger.info("[%s] Creating new ChatWorker", chat_mid[:8])
            worker = self._new_worker(chat_mid)
            self._workers[key] = worker
            worker.start()
        elif key in self._workers:
            logger.debug("[%s] Worker already exists", chat_mid[:8])

    def remove_watched_chat(self, chat_mid: str):
        """Remove a chat from watch list."""
        if chat_mid in self.watched_chats:
            self.watched_chats.remove(chat_mid)

        # Stop the worker if running
        key = (chat_mid, None)
        if key in self._workers:
            self._workers[key].stop()
            del self._workers[key]

    def add_watched_thread(self, chat_mid: str, thread_mid: str):
        """特定スレッドを監視対象に追加し、動いていればワーカーを起動する。"""
        key = (chat_mid, thread_mid)
        logger.debug(
            "[%s/%s] add_watched_thread called, running=%s, in_workers=%s",
            chat_mid[:8], thread_mid[:8], self._running, key in self._workers,
        )

        if key not in self.watched_threads:
            self.watched_threads.append(key)

        if self._running and key not in self._workers:
            logger.info("[%s/%s] Creating new thread ChatWorker", chat_mid[:8], thread_mid[:8])
            worker = self._new_worker(chat_mid, thread_mid=thread_mid)
            self._workers[key] = worker
            worker.start()
        elif key in self._workers:
            logger.debug("[%s/%s] Thread worker already exists", chat_mid[:8], thread_mid[:8])

    def remove_watched_thread(self, chat_mid: str, thread_mid: str):
        """特定スレッドの監視を解除する。"""
        key = (chat_mid, thread_mid)
        if key in self.watched_threads:
            self.watched_threads.remove(key)

        if key in self._workers:
            self._workers[key].stop()
            del self._workers[key]

    def start(
        self,
        watched_chats: List[str] = None,
        on_event: Optional[Callable[[int, Any], None]] = None,
        fetch_type: int = 2,
        on_error: Optional[Callable[[str, Exception], None]] = None,
    ):
        """
        Start polling.

        Args:
            watched_chats: List of chat MIDs to watch
            on_event: Callback function(service_type, event)
            fetch_type: 1=Default, 2=PrefetchByServer (recommended)
            on_error: Callback function(chat_mid, exception), called
                whenever a chat's fetch fails (e.g. SquareErrorCode.NOT_FOUND
                after being kicked). The manager takes no action on its
                own -- register this to decide what a failure means and
                react (rejoin, remove_watched_chat, alert someone, ...).
        """
        if self._running:
            logger.warning("Polling is already running")
            return

        if watched_chats:
            self.watched_chats = watched_chats
        if on_event:
            self.on_event = on_event
        if on_error:
            self.on_error = on_error
        self.fetch_type = fetch_type

        self._running = True
        self._event_queue = queue.Queue()

        # Start dispatcher
        self._dispatcher = DispatchWorker(self._event_queue, self.on_event)
        self._dispatcher.start()

        # Start chat workers
        for chat_mid in self.watched_chats:
            worker = self._new_worker(chat_mid)
            self._workers[(chat_mid, None)] = worker
            worker.start()

        # Start thread workers (以前 add_watched_thread() で登録済みのもの)
        for chat_mid, thread_mid in self.watched_threads:
            worker = self._new_worker(chat_mid, thread_mid=thread_mid)
            self._workers[(chat_mid, thread_mid)] = worker
            worker.start()

        logger.info(
            "Polling started: %d worker(s) (%d chat + %d thread), 1 dispatcher",
            len(self._workers), len(self.watched_chats), len(self.watched_threads)
        )

    def stop(self):
        """Stop polling."""
        if not self._running:
            return

        self._running = False

        # Stop all chat workers
        for worker in self._workers.values():
            worker.stop()

        # Stop dispatcher
        if self._dispatcher:
            self._dispatcher.stop()

        # Wait for threads to finish
        for worker in self._workers.values():
            worker.join(timeout=1.0)
        if self._dispatcher:
            self._dispatcher.join(timeout=1.0)

        self._workers.clear()
        self._dispatcher = None

        logger.info("Polling stopped")
