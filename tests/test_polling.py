#!/usr/bin/env python3
"""PollingManager, and the reply targeting it used to exercise.

The previous version of this file tested a `Client._handle_operation` and a
`Message(dump, client)` wrapper that no longer exist -- it had been failing
on every run for a long time. It is rewritten here against the current API:
PollingManager's worker/queue plumbing (which had no coverage at all) and
TalkMessage's reply targeting (which had coverage for group chats only, and
was wrong for 1:1).
"""

import os
import queue
import tempfile

import pytest

from linepy.base import BaseClient
from linepy.exceptions import LineException
from linepy.realtime.message import TalkMessage, reply_target
from linepy.realtime.polling import ChatWorker, DispatchWorker, PollingManager

ME = "u" + "0" * 32
OTHER = "u" + "1" * 32
GROUP = "c" + "2" * 32
ROOM = "r" + "3" * 32
CHAT = "m" + "4" * 32


@pytest.fixture
def client():
    client = BaseClient(
        device="DESKTOPMAC", storage=os.path.join(tempfile.mkdtemp(), "s.json")
    )
    client.mid = ME
    return client


# ---- reply targeting -------------------------------------------------------


@pytest.mark.parametrize(
    "sender,to,expected",
    [
        # Group / room: reply goes to the chat.
        (OTHER, GROUP, GROUP),
        (OTHER, ROOM, ROOM),
        (ME, GROUP, GROUP),
        # 1:1 we received: `to` is us, so answer the sender.
        (OTHER, ME, OTHER),
        # 1:1 we sent: `to` is already the other party.
        (ME, OTHER, OTHER),
        # Missing sender: nothing better than `to`.
        (None, OTHER, OTHER),
        (None, None, None),
    ],
)
def test_reply_target(sender, to, expected):
    assert reply_target(sender, to, ME) == expected


def _talk_message(client, sender, to):
    return TalkMessage(
        {"from_": sender, "to": to, "id_": "MSG1", "text": "hi"}, client
    )


def test_reply_in_a_group_goes_to_the_group(client):
    sent = []
    client.send_message = lambda to, text, **kw: sent.append((to, text)) or {}

    _talk_message(client, OTHER, GROUP).reply("pong")

    assert sent == [(GROUP, "pong")]


def test_reply_in_a_one_to_one_goes_to_the_sender(client):
    """reply() used to send to `to`, which in a received 1:1 message is us."""
    sent = []
    client.send_message = lambda to, text, **kw: sent.append((to, text)) or {}

    message = _talk_message(client, OTHER, ME)

    assert message.reply_target == OTHER
    message.reply("pong")
    assert sent == [(OTHER, "pong")]


def test_reply_quotes_the_original(client):
    sent = []
    client.send_message = lambda to, text, **kw: sent.append(kw) or {}

    _talk_message(client, OTHER, GROUP).reply("pong")

    assert sent == [{"related_message_id": "MSG1"}]


# ---- PollingManager --------------------------------------------------------


class _Response:
    def __init__(self, sync_token=None, events=(), continuation_token=None):
        self.sync_token = sync_token
        self.events = list(events)
        self.continuation_token = continuation_token


def test_dispatch_worker_drains_the_queue():
    q = queue.Queue()
    seen = []
    worker = DispatchWorker(q, lambda service, event: seen.append((service, event)))
    worker.start()
    try:
        q.put((3, "A"))
        q.put((3, "B"))
        q.join()
    finally:
        worker.stop()
        worker.join(timeout=2)

    assert seen == [(3, "A"), (3, "B")]


def test_chat_worker_fetches_with_the_stored_sync_token(client):
    calls = []

    def fetch(**kwargs):
        calls.append(kwargs)
        return _Response(sync_token="TOK2", events=["E1"])

    client.square.fetchSquareChatEvents = fetch
    client.token_manager.set_square_sync_token(CHAT, "TOK1")

    q = queue.Queue()
    worker = ChatWorker(client, CHAT, q, client.token_manager, fetch_type=2)
    worker._fetch_once()

    assert calls[0]["syncToken"] == "TOK1"
    assert calls[0]["squareChatMid"] == CHAT
    assert q.get_nowait() == (3, "E1")


def test_chat_worker_persists_the_new_sync_token(client):
    client.square.fetchSquareChatEvents = lambda **kw: _Response(sync_token="TOK2")
    client.token_manager.set_square_sync_token(CHAT, "TOK1")

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._fetch_once()

    assert client.token_manager.get_square_sync_token(CHAT) == "TOK2"


def test_chat_worker_initialises_a_missing_token(client):
    calls = []

    def fetch(*args, **kwargs):
        # _init_token passes the chat mid positionally.
        calls.append({"args": args, **kwargs})
        return _Response(sync_token="TOK1")

    client.square.fetchSquareChatEvents = fetch
    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)

    assert worker.sync_token is None
    worker._fetch_once()  # no token yet -> initialises instead of fetching

    assert calls[0]["limit"] == 1
    assert worker.sync_token == "TOK1"
    assert client.token_manager.get_square_sync_token(CHAT) == "TOK1"


# ---- ChatWorker: recovering from "not a member of this chat" ------------
#
# fetchSquareChatEvents answers a kick (or a rebuilt OC) with
# LineException(404, ...) -- SquareErrorCode.NOT_FOUND, the same code LINE
# uses for "you are not a member of this chat". _init_token used to just log
# that and let the caller retry forever, as fast as the network allowed (it
# swallowed its own exception, so run()'s except-and-backoff never even saw
# it). It now tries rejoining the chat once before giving up.


def _not_found():
    return LineException(404, "このオープンチャットのメンバーではありません。")


def test_not_found_error_triggers_a_rejoin_that_recovers(client):
    calls = []

    def fetch(*a, **kw):
        calls.append("fetch")
        if len(calls) == 1:
            raise _not_found()
        return _Response(sync_token="TOK1")

    client.square.fetchSquareChatEvents = fetch
    client.square.joinSquareChat = lambda chat_mid: calls.append(("join", chat_mid))

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._init_token()

    assert calls == ["fetch", ("join", CHAT), "fetch"]
    assert worker.sync_token == "TOK1"
    assert worker._running is False  # never started via run(); untouched


def test_rejoin_failure_gives_up_without_raising(client):
    client.square.fetchSquareChatEvents = lambda *a, **kw: (_ for _ in ()).throw(_not_found())
    client.square.joinSquareChat = lambda chat_mid: (_ for _ in ()).throw(RuntimeError("nope"))

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True  # simulate run() having started it

    worker._init_token()  # must not raise

    assert worker.sync_token is None
    assert worker._running is False  # stop() was called: this chat is done


def test_still_not_found_after_rejoin_gives_up(client):
    client.square.fetchSquareChatEvents = lambda *a, **kw: (_ for _ in ()).throw(_not_found())
    client.square.joinSquareChat = lambda chat_mid: None  # "succeeds" but doesn't help

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True

    worker._init_token()

    assert worker.sync_token is None
    assert worker._running is False


def test_rejoin_is_attempted_at_most_once(client):
    calls = []
    def failing_fetch(*a, **kw):
        calls.append("fetch")
        raise _not_found()

    client.square.fetchSquareChatEvents = failing_fetch
    client.square.joinSquareChat = lambda chat_mid: calls.append("join")

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True
    worker._init_token()  # first 404: tries to rejoin, still fails -> gives up
    assert calls.count("join") == 1

    worker._running = True  # pretend it's still going, to isolate the guard
    worker._init_token()  # a second 404 must not try to rejoin again

    assert calls.count("join") == 1


def test_an_ordinary_error_does_not_trigger_a_rejoin(client):
    calls = []
    client.square.fetchSquareChatEvents = lambda *a, **kw: (_ for _ in ()).throw(
        LineException(500, "server error")
    )
    client.square.joinSquareChat = lambda chat_mid: calls.append(chat_mid)

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True

    worker._init_token()

    assert calls == []
    assert worker._running is True  # not a membership problem -- keep going


def test_fetch_once_backs_off_after_a_failed_init_that_keeps_retrying(client, monkeypatch):
    """The tight-loop bug: _init_token swallowed its exception, so a
    persistent non-membership failure spun with no delay at all."""
    client.square.fetchSquareChatEvents = lambda *a, **kw: (_ for _ in ()).throw(
        LineException(500, "server error")
    )
    slept = []
    monkeypatch.setattr(
        "linepy.realtime.polling.time.sleep", lambda s: slept.append(s)
    )

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True

    worker._fetch_once()

    assert slept == [ChatWorker.RETRY_DELAY_SECONDS]


def test_fetch_once_does_not_sleep_once_giving_up(client, monkeypatch):
    """No point backing off right before the thread exits."""
    client.square.fetchSquareChatEvents = lambda *a, **kw: (_ for _ in ()).throw(_not_found())
    client.square.joinSquareChat = lambda chat_mid: (_ for _ in ()).throw(RuntimeError("nope"))
    slept = []
    monkeypatch.setattr(
        "linepy.realtime.polling.time.sleep", lambda s: slept.append(s)
    )

    worker = ChatWorker(client, CHAT, queue.Queue(), client.token_manager)
    worker._running = True

    worker._fetch_once()

    assert worker._running is False
    assert slept == []


def test_manager_tracks_watched_chats_before_start(client):
    manager = PollingManager(client)
    manager.add_watched_chat(CHAT)
    manager.add_watched_chat(CHAT)  # idempotent

    assert manager.watched_chats == [CHAT]
    assert manager._workers == {}  # not running, so no threads yet


def test_manager_stop_is_safe_before_start(client):
    PollingManager(client).stop()
