# -*- coding: utf-8 -*-
"""
Bot core for LINE OC Bot

Bot本体 - イベントディスパッチャー
"""

import json
import logging
import random
import threading
import time
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Type

from linepy.base import BaseClient
from linepy.helpers.square import SquareEventData
from linepy.models import SquareEvent, SquareEventType

from line_bot.domain.openchat import ChatRoom, GlobalScope, OpenChatSpace, ScopeNode
from line_bot.helpers.square_member import get_member_display_name
from line_bot.infra.repository import GlobalRepository, OpenChatRepository

from .base import BaseModule
from .context import JoinContext, LeaveContext, MessageContext, RawEventContext, ReadContext
from .storage import ChatStorage, GlobalStorage, SquareStorage
from .watch_storage import WatchStorage

logger = logging.getLogger("line_bot")


class Bot:
    """
    LINE OC Bot 本体

    イベントを受け取り、登録されたモジュールにディスパッチする。

    Example:
        client = BaseClient(device="ANDROID", storage=".bot_storage.json")
        client.auto_login()

        bot = Bot(client)
        bot.register(TestModule)
        bot.start(["m1234...", "m5678..."])
    """

    def __init__(
        self,
        client: BaseClient,
        data_dir: Path = Path("data"),
        receive_all_events: bool = False,
    ):
        """
        Args:
            client: BaseClient インスタンス
            data_dir: ストレージ保存先
            receive_all_events: True にすると、RECEIVE_MESSAGE/既読/入室/退室
                以外の全イベント (リアクション通知、メンバー情報更新通知 等、
                今まで黙って捨てられていたもの) も
                BaseModule.on_raw_event() へディスパッチするようになる。
                デフォルトは False (今までどおり4種のみ処理)。
        """
        self.client = client
        self.data_dir = Path(data_dir)
        self.receive_all_events = receive_all_events

        # モジュール
        self.modules: List[BaseModule] = []

        # ドメインリポジトリ & 4階層コンテナ基盤 (Global -> OC -> Room -> Thread)
        self.global_repo = GlobalRepository(self.data_dir)
        self.global_scope: GlobalScope = self.global_repo.scope
        self.oc_repo = OpenChatRepository(self.data_dir, self.global_scope)

        # 互換ストレージファサード
        self.global_storage = GlobalStorage(self.data_dir, scope=self.global_scope)
        self._chat_storages: Dict[str, ChatStorage] = {}
        self._square_storages: Dict[str, SquareStorage] = {}
        self.watch_storage = WatchStorage(path=str(self.data_dir / "watch_list.json"))

        # chat_mid → square_mid マッピング
        self._chat_to_square: Dict[str, str] = {}

        # square_mid → 自分(Bot)のSquareMemberMid マッピング
        # (p始まり。SquareMid単位で割り当てられる、clientのmid(u始まり)とは
        # 別物のID。メンション判定等、Square内で自分を特定する用途に必要)
        self._my_square_member_mids: Dict[str, str] = {}

        # 監視中のチャット
        self.watched_chats: List[str] = []

        # 404 (メンバーではない) で joinSquare を試みたチャット
        # (このプロセス内では1回だけ試す -- 直らないのに毎リトライで
        # joinSquare を叩き続けるのを防ぐ)
        self._rejoin_attempted: set = set()

        # 直近メッセージのキャッシュ (message_id -> info)
        # リプライ先メッセージの本文/送信者を引くために使う (!make など)。
        # メモリ限定・プロセス起動後に受信した分のみ。
        self._recent_messages: Dict[str, dict] = {}
        self._recent_message_order: deque = deque(maxlen=500)

        # start() を呼んだ時刻 (ms epoch)。
        # 起動直後に流れ込む過去のバックログイベント (createdTime がこれより
        # 前のもの) を無視するために使う。start() 前は None。
        self.started_at_ms: Optional[float] = None

    # ========== モジュール管理 ==========

    def register(self, module_class: Type[BaseModule]) -> None:
        """モジュールを登録（優先度順にソート）"""
        module = module_class(self)
        self.modules.append(module)
        # 優先度が高い順にソート
        self.modules.sort(key=lambda m: m.priority, reverse=True)
        module.on_load()
        logger.info("Module registered: %s (priority=%d)", module.name, module.priority)

    def unregister(self, module_name: str) -> bool:
        """モジュールを登録解除"""
        for i, module in enumerate(self.modules):
            if module.name == module_name:
                module.on_unload()
                del self.modules[i]
                logger.info("Module unregistered: %s", module_name)
                return True
        return False

    def get_module(self, module_name: str) -> Optional[BaseModule]:
        """モジュールを取得"""
        for module in self.modules:
            if module.name == module_name:
                return module
        return None

    # ========== 表示名解決 ==========

    def resolve_member_name(self, member_mid: str, hint: Optional[str] = None) -> str:
        """
        メンバーの表示名を取得する。

        イベントに名前が乗っていれば (hint) それを使い、無ければ毎回
        getSquareMember で引き直す。ニックネーム変更でキャッシュが
        stale化し、別メンバーの現在の名前と偶然一致して「名前が
        入れ替わった」ように見える事故を避けるため、あえてキャッシュ
        しない。
        """
        if hint:
            return hint
        return get_member_display_name(self.client, member_mid)

    # ========== メッセージキャッシュ ==========

    def remember_message(self, message_id: str, **info) -> None:
        """メッセージ情報をキャッシュする(リプライ参照用)"""
        if not message_id:
            return
        if message_id not in self._recent_messages:
            self._recent_message_order.append(message_id)
            # deque が maxlen を超えて古いキーを追い出した分をパージ
            if len(self._recent_message_order) == self._recent_message_order.maxlen:
                valid = set(self._recent_message_order)
                for key in list(self._recent_messages.keys()):
                    if key not in valid:
                        del self._recent_messages[key]
        info["message_id"] = message_id
        self._recent_messages[message_id] = info

    def get_cached_message(self, message_id: str) -> Optional[dict]:
        """キャッシュ済みメッセージ情報を取得(見つからなければ None)"""
        return self._recent_messages.get(message_id)

    def get_recent_messages(self, chat_mid: str, limit: int = 10) -> List[dict]:
        """
        指定チャットの直近メッセージをキャッシュから取得する(古い順)。

        _recent_message_order は全チャット共通の受信順キャッシュなので、
        ここで chat_mid が一致するものだけに絞り込む。プロセス起動後に
        受信した分のみが対象(キャッシュは最大500件で古いものから破棄)。
        """
        if not chat_mid or limit <= 0:
            return []

        matched: List[dict] = []
        for message_id in reversed(self._recent_message_order):
            info = self._recent_messages.get(message_id)
            if info and info.get("chat_mid") == chat_mid:
                matched.append(info)
                if len(matched) >= limit:
                    break
        matched.reverse()
        return matched

    # NOTE: 輻輳/レート制限系の一時的なエラー (EAGAIN 等の OSError, httpx の
    # 接続断, "しばらくしてから..." な 400) に対するリトライは
    # linepy.services.base.ServiceBase._call() に一本化されている。
    # sendMessage/fetchSquareChatEvents/getSquareChat 等どの呼び出しでも
    # そこで自動的に吸収されるので、line_bot 側で個別にラップする必要はない。

    def find_message(self, chat_mid: str, message_id: str, limit: int = 5000) -> Optional[dict]:
        """
        メッセージ情報を検索する。

        まずキャッシュを見て、無ければチャット履歴を遡って探す
        (最大 limit 件)。見つかった分はついでにキャッシュへ積む。

        実機検証メモ:
        - fetchSquareChatEvents の limit は 200 が上限 (201 以上は 400 エラー)。
        - continuationToken を使ったページングは機能しない
          (direction=FORWARD のままだと、トークンを渡しても常に同じ最新
          ウィンドウが返ってくる)。
        - 過去へ遡るには direction=BACKWARD(2) を指定し、"どこから遡るか"の
          起点として前回レスポンスの sync_token を syncToken に渡す必要が
          ある。これで実際にメッセージIDが単調に古くなっていくのを確認済み。
        """
        cached = self.get_cached_message(message_id)
        if cached:
            return cached

        # サーバ側の上限は実測で 200 (201 以上は 400 エラー)
        batch_size = 200

        # 起点を掴むための最初の1発 (最新ウィンドウ, direction=FORWARD)
        try:
            resp = self.client.square.fetchSquareChatEvents(
                squareChatMid=chat_mid,
                limit=min(batch_size, limit),
                direction=1,
            )
        except Exception as e:
            logger.warning("[find_message] initial fetchSquareChatEvents failed: %s", e)
            return None

        scanned = 0

        while resp is not None:
            events = resp.events or []
            if not events:
                break

            found: Optional[dict] = None
            for event in events:
                data = SquareEventData.from_event(event)
                scanned += 1

                if data.square_event_type != SquareEventType.RECEIVE_MESSAGE or not data.message_id:
                    continue

                info = {
                    "sender_mid": data.member_mid,
                    # 大量にスキャンする間は API を叩かず hint のみ使う
                    # (無ければ "???")。実際に見つかった1件だけ、下で
                    # getSquareMember 経由の正式な名前に解決し直す。
                    "sender_name": data.sender_name or "???",
                    "text": data.message_text,
                    "square_mid": data.square_mid,
                    "chat_mid": chat_mid,
                    "raw_event": event,
                }
                self.remember_message(data.message_id, **info)

                if data.message_id == message_id:
                    found = info

                if scanned >= limit:
                    break

            if found:
                resolved_name = self.resolve_member_name(
                    found["sender_mid"], hint=None if found["sender_name"] == "???" else found["sender_name"]
                )
                found["sender_name"] = resolved_name
                self.remember_message(message_id, **found)
                return found
            if scanned >= limit:
                break

            # 今のウィンドウを要求するのに使ったトークンを起点に、
            # さらに過去(BACKWARD)へ1ページ遡る。
            request_anchor = resp.sync_token
            if not request_anchor:
                break

            try:
                next_resp = self.client.square.fetchSquareChatEvents(
                    squareChatMid=chat_mid,
                    syncToken=request_anchor,
                    limit=min(batch_size, limit - scanned),
                    direction=2,  # BACKWARD
                )
            except Exception as e:
                logger.warning("[find_message] fetchSquareChatEvents (backward) failed: %s", e)
                break

            # 新しいレスポンスが空 or トークンが進んでいない = これ以上遡れない
            if not next_resp or not next_resp.events or next_resp.sync_token == request_anchor:
                break

            resp = next_resp

        return None

    def find_message_range(
        self,
        chat_mid: str,
        message_id: str,
        count: int = 1,
        search_limit: int = 5000,
        all_events: bool = False,
        up: int = 0,
    ) -> List[dict]:
        """
        指定メッセージを中心に、未来方向(down/count)・過去方向(up)へ
        それぞれ指定件数分の情報を返す (!真理眼 [down N] [up N] [all] 用)。

        Args:
            count: 対象を含めて未来方向(down)へ数える件数。既定1 = 対象のみ。
            up: 対象より過去方向(up)へ追加で遡る件数。既定0 = 遡らない。
            all_events: False (既定) だとメッセージ (RECEIVE_MESSAGE) のみ
                数える/対象にする。True にすると、リアクション通知や
                既読通知、メンバー情報更新通知など、メッセージ以外の
                イベントも1件として数え、そのまま結果に含める。

        実機検証メモ (重要): 個々のイベント自身が持つ sync_token を起点に
        direction=FORWARD(1) で「対象より未来方向」を取得する方式は、
        対象が最近のメッセージなら機能するが、**古い sync_token には
        有効期限があり** (実測: 数時間~1日程度は成功、約17日前の
        トークンでは常に "しばらくしてから..." な 400 で失敗し、
        リトライしても絶対に回復しない) 、古いメッセージに対しては
        使えないことが判明した。

        そのため実装は BACKWARD 探索一本に統一する: find_message と同じ
        「今から過去へ direction=BACKWARD で遡る」スキャンを行い、
        スキャン順 (新しい→古い) にバッファへ積んでいく。対象メッセージが
        見つかった時点で、それより「新しい」= バッファ内でそれより前に
        積まれたものは自動的に全部揃っているので、そのままそこから
        必要数だけ取り出せる (対象より過去へは1件も遡る必要がない)。

        Returns:
            古い→新しい順の情報リスト (up 分 → 対象 → down 分)。
            up=0 の場合は従来通り先頭が対象メッセージ自身になる。
            メッセージ以外のイベントは "text"/"sender_name" が None になる。
            対象メッセージ自体が見つからなければ空リスト。
        """
        cached = self.get_cached_message(message_id)
        if cached and count <= 1 and up <= 0:
            return [cached]

        batch_size = 200

        try:
            resp = self.client.square.fetchSquareChatEvents(
                squareChatMid=chat_mid,
                limit=min(batch_size, search_limit),
                direction=1,  # 起点を掴むための最初の1発 (最新ウィンドウ)
            )
        except Exception as e:
            logger.warning("[find_message_range] initial fetchSquareChatEvents failed: %s", e)
            return []

        # スキャン順 (新しい→古い) にそのまま積むバッファ。
        # target_index が確定した時点で、buffer[:target_index] には
        # 「対象より新しいもの」が漏れなく揃っている。
        buffer: List[dict] = []
        target_index: Optional[int] = None
        scanned = 0

        while resp is not None:
            events = resp.events or []
            if not events:
                break

            for event in events:
                data = SquareEventData.from_event(event)
                scanned += 1

                is_message = (
                    data.square_event_type == SquareEventType.RECEIVE_MESSAGE
                    and bool(data.message_id)
                )

                if is_message:
                    info = {
                        "sender_mid": data.member_mid,
                        "sender_name": data.sender_name or "???",
                        "text": data.message_text,
                        "square_mid": data.square_mid,
                        "chat_mid": chat_mid,
                        "event_type": data.square_event_type,
                        "raw_event": event,
                        "_message_id": data.message_id,
                    }
                    self.remember_message(
                        data.message_id, **{k: v for k, v in info.items() if k != "_message_id"}
                    )
                elif all_events:
                    info = {
                        "sender_mid": data.member_mid,
                        "sender_name": None,
                        "text": None,
                        "square_mid": data.square_mid or None,
                        "chat_mid": chat_mid,
                        "event_type": data.square_event_type,
                        "raw_event": event,
                        "_message_id": None,
                    }
                else:
                    continue  # メッセージ以外は all_events=False なら捨てる

                buffer.append(info)

                if is_message and data.message_id == message_id:
                    target_index = len(buffer) - 1

                # 対象を見つけた後、過去方向(up)へ指定件数分だけ追加で
                # 遡ったら、それ以上は不要。
                if target_index is not None and (len(buffer) - 1 - target_index) >= up:
                    break

            if target_index is not None and (len(buffer) - 1 - target_index) >= up:
                break
            if scanned >= search_limit:
                break

            request_anchor = resp.sync_token
            if not request_anchor:
                break

            try:
                next_resp = self.client.square.fetchSquareChatEvents(
                    squareChatMid=chat_mid,
                    syncToken=request_anchor,
                    limit=min(batch_size, search_limit - scanned),
                    direction=2,  # BACKWARD
                )
            except Exception as e:
                logger.warning("[find_message_range] fetchSquareChatEvents (backward) failed: %s", e)
                break

            if not next_resp or not next_resp.events or next_resp.sync_token == request_anchor:
                break

            resp = next_resp

        if target_index is None:
            return []

        # buffer は新しい→古いの順 (index 0 が最新)。target_index より
        # 小さいインデックスは「対象より新しい (未来方向/down)」もの、
        # 大きいインデックスは「対象より古い (過去方向/up)」もの。
        # down は count 件 (対象含む)、up は up 件だけ切り出し、
        # 古い→新しいの順に反転する (up=0 なら従来通り先頭が対象)。
        start = max(0, target_index - (count - 1))
        end = min(len(buffer), target_index + 1 + up)
        results = list(reversed(buffer[start:end]))

        # 名前解決は実際に返す分だけ (バッファ全体には無駄にAPIを叩かない)
        for info in results:
            if info.get("sender_name") == "???":
                info["sender_name"] = self.resolve_member_name(info["sender_mid"])
            info.pop("_message_id", None)

        return results

    # ========== OCコンテナ / ストレージ管理 ==========

    def get_space(self, square_mid: str) -> OpenChatSpace:
        """OpenChat (SquareMid) ごとの独立コンテナを取得"""
        return self.oc_repo.get_space(square_mid)

    def get_room(self, square_mid: str, chat_mid: str) -> ChatRoom:
        """OC配下のトークルーム / サブトークコンテナを取得"""
        return self.oc_repo.get_room(square_mid, chat_mid)

    def resolve_scope(
        self,
        square_mid: Optional[str] = None,
        chat_mid: Optional[str] = None,
        thread_mid: Optional[str] = None,
    ) -> ScopeNode:
        """Global -> OC -> Room -> Thread のうち最深の ScopeNode を解決"""
        if not square_mid:
            return self.global_scope
        space = self.get_space(square_mid)
        if not chat_mid:
            return space
        room = self.get_room(square_mid, chat_mid)
        if thread_mid:
            return room.get_thread(thread_mid)
        return room

    def get_storage(self, chat_mid: str) -> ChatStorage:
        """互換API: チャット（部屋）のストレージファサードを取得"""
        square_mid = self._chat_to_square.get(chat_mid)
        room = self.get_room(square_mid, chat_mid) if square_mid else None
        existing = self._chat_storages.get(chat_mid)
        if existing is None or (existing._room is None and room is not None):
            existing = ChatStorage(chat_mid, self.data_dir, room=room)
            self._chat_storages[chat_mid] = existing
        return existing

    get_chat_storage = get_storage

    def get_square_storage(self, square_mid: str) -> SquareStorage:
        """互換API: Square（OC全体）のストレージファサードを取得"""
        if square_mid not in self._square_storages:
            space = self.get_space(square_mid)
            self._square_storages[square_mid] = SquareStorage(
                square_mid, self.data_dir, space=space
            )
        return self._square_storages[square_mid]

    def get_square_mid(self, chat_mid: str) -> Optional[str]:
        """SquareChatMid から SquareMid を取得"""
        return self._chat_to_square.get(chat_mid)

    def _fetch_square_mid(self, chat_mid: str) -> Optional[str]:
        """chat_mid (SquareChatMid, m始まり) から SquareMid (s始まり) を取得してキャッシュ"""
        if chat_mid in self._chat_to_square:
            return self._chat_to_square[chat_mid]

        try:
            res = self.client.square.getSquareChat(chat_mid)
            if res.square_chat and res.square_chat.square_mid:
                square_mid = res.square_chat.square_mid
                self._chat_to_square[chat_mid] = square_mid
                room_name = getattr(res.square_chat, "name", None)
                if room_name:
                    try:
                        self.get_room(square_mid, chat_mid).set_name(room_name)
                    except Exception:
                        pass
                logger.debug("Cached mapping: chat_mid=%s -> square_mid=%s", chat_mid[:12], square_mid[:12])
                return square_mid
        except Exception as e:
            logger.warning("Failed to get SquareMid for chat_mid=%s: %s", chat_mid, e)

        return None

    def get_my_square_member_mid(self, square_mid: str) -> Optional[str]:
        """
        指定SquareでのBot自身のSquareMemberMid (p始まり) を取得してキャッシュする。

        client.mid はLINEの共通アカウントMID(u始まり)で、Square内の
        メンション(contentMetadataのMENTIONEES)等はこれとは別のSquare固有
        のSquareMemberMidを使う。比較を誤ると「自分へのメンションなのに
        気づけない」事故になるので、このメソッド経由で正しいIDを取る。
        """
        if not square_mid:
            return None
        if square_mid in self._my_square_member_mids:
            return self._my_square_member_mids[square_mid]

        try:
            res = self.client.square.getSquare(square_mid)
            mid = getattr(res.my_membership, "square_member_mid", None) if res.my_membership else None
            if mid:
                self._my_square_member_mids[square_mid] = mid
                logger.debug("Cached mapping: square_mid=%s -> my_square_member_mid=%s", square_mid[:12], mid[:12])
                return mid
        except Exception as e:
            logger.warning("Failed to get my SquareMemberMid for square_mid=%s: %s", square_mid, e)

        return None

    # ========== スレッド関連 ==========
    #
    # LINE Square の「スレッド」機能。実機検証の結果:
    #   - getSquareThreadMid(chatMid, messageId) は、そのメッセージがまだ
    #     スレッド化されていなくても呼べて、その場でスレッドを払い出して
    #     くれる(createSquareChatThread 等の専用APIは実在せず/壊れている
    #     ため、これが事実上の「スレッド作成」API)。
    #   - スレッド内のイベントは、通常チャットの購読とは別に
    #     fetchSquareChatEvents(..., threadMid=...) で個別に購読しないと
    #     一切流れてこない。そのため PollingManager に
    #     add_watched_thread/remove_watched_thread を追加してある
    #     (linepy/realtime/polling.py)。

    def get_or_create_thread(self, chat_mid: str, message_id: str) -> Optional[str]:
        """指定メッセージに紐づくスレッドMIDを解決する(無ければ新規作成される)"""
        try:
            res = self.client.square.getSquareThreadMid(chat_mid, message_id)
            return getattr(res, "thread_mid", None)
        except Exception as e:
            logger.warning(
                "Failed to resolve/create thread for chat_mid=%s message_id=%s: %s",
                chat_mid[:12], message_id, e,
            )
            return None

    def watch_thread(self, chat_mid: str, thread_mid: str) -> None:
        """
        特定スレッドのポーリングを開始する。

        Pollingが起動済みなら即座にワーカーを立てる。未起動なら
        PollingManager側のwatched_threadsに記録だけされ、次回start()時に
        まとめて起動する(add_watched_chatと同じ挙動)。
        """
        if hasattr(self.client, 'polling') and self.client.polling:
            self.client.polling.add_watched_thread(chat_mid, thread_mid)
            logger.info("[%s/%s] Watching thread", chat_mid[:12], thread_mid[:12])

    def unwatch_thread(self, chat_mid: str, thread_mid: str) -> None:
        """特定スレッドのポーリングを停止する"""
        if hasattr(self.client, 'polling') and self.client.polling:
            self.client.polling.remove_watched_thread(chat_mid, thread_mid)
            logger.info("[%s/%s] Stopped watching thread", chat_mid[:12], thread_mid[:12])

    # ========== Polling エラー処理 ==========
    #
    # linepy の PollingManager/ChatWorker はエラーを observable にするだけで、
    # 中身の判断や復旧処理は一切行わない (on_error(chat_mid, exc) を呼ぶだけ)。
    # 「404 = メンバーではない → joinSquare で復帰」の判断と実行はここ、bot側の
    # 責務。

    def _on_polling_error(self, chat_mid: str, exc: Exception) -> None:
        """PollingManager の on_error コールバック。"""
        if getattr(exc, "code", None) != 404:
            logger.warning("[%s] Polling error: %s", chat_mid[:12], exc)
            return

        if chat_mid in self._rejoin_attempted:
            # 一度試して直らなかったチャット。毎リトライ周期で joinSquare を
            # 叩き続けるのは避ける。
            return
        self._rejoin_attempted.add(chat_mid)

        logger.info("[%s] Not a member (404) -- attempting to rejoin", chat_mid[:12])

        square_mid = self._fetch_square_mid(chat_mid)
        if not square_mid:
            logger.warning(
                "[%s] Could not resolve its Square -- giving up", chat_mid[:12]
            )
            self._give_up_on_chat(chat_mid)
            return

        profile = getattr(self.client, "profile", None)
        display_name = getattr(profile, "display_name", None) or "Bot"

        try:
            self.client.square.joinSquare(
                squareMid=square_mid,
                displayName=display_name,
                squareChatMid=chat_mid,
            )
            logger.info("[%s] Rejoined -- resuming", chat_mid[:12])
        except Exception as join_exc:
            logger.warning(
                "[%s] Rejoin failed (%s) -- giving up on this chat",
                chat_mid[:12], join_exc,
            )
            self._give_up_on_chat(chat_mid)

    def _give_up_on_chat(self, chat_mid: str) -> None:
        """
        このチャットの監視を諦める。

        メモリ上 (watched_chats, polling) だけでなく、永続データ
        (data/watch_list.json) からも削除する。ここで消しておかないと
        プロセス再起動のたびに「メンバーではない」チャットを watch_list
        から読み込んでは同じエラーを繰り返すことになる。
        """
        if chat_mid in self.watched_chats:
            self.watched_chats.remove(chat_mid)

        polling = getattr(self.client, "polling", None)
        if polling:
            polling.remove_watched_chat(chat_mid)

        removed = self.watch_storage.remove_watched(chat_mid)
        if removed:
            logger.info("[%s] Removed from persisted watch list", chat_mid[:12])

    # ========== イベント処理 ==========

    def _on_push_event(self, service_type: int, event: SquareEvent) -> None:
        """Push イベントを処理"""
        chat_mid_for_error: Optional[str] = None
        try:
            # 起動前 (= このプロセスが始まる前) に作られたイベントは
            # 「過去のバックログが起動直後に一気に流れ込んで反応してしまう」
            # のを防ぐため無視する。event.created_time は ms epoch。
            if (
                self.started_at_ms is not None
                and event.created_time
                and event.created_time < self.started_at_ms
            ):
                logger.debug(
                    "[EVENT] Skipped backlog event (created_time=%s < started_at=%s)",
                    event.created_time, self.started_at_ms,
                )
                return

            data = SquareEventData.from_event(event)
            chat_mid_for_error = data.square_chat_mid

            # デバッグ: イベントタイプを表示
            logger.debug("[EVENT] type=%s chat=%s", data.square_event_type, data.square_chat_mid[:12] if data.square_chat_mid else "?")

            if data.square_event_type == SquareEventType.RECEIVE_MESSAGE:
                self._handle_message(data, event)

            elif data.square_event_type == SquareEventType.NOTIFIED_MARK_AS_READ:
                self._handle_read(data, event)

            elif data.square_event_type == SquareEventType.NOTIFIED_JOIN_SQUARE_CHAT:
                self._handle_join(data, event)

            elif data.square_event_type == SquareEventType.NOTIFIED_LEAVE_SQUARE_CHAT:
                self._handle_leave(data, event)

            elif self.receive_all_events:
                # RECEIVE_MESSAGE/既読/入室/退室 以外の全イベント
                # (リアクション通知、メンバー情報更新通知 等)。
                # receive_all_events=True のときだけここに来る。
                self._handle_raw_event(data, event)

        except Exception as e:
            logger.exception("Error handling event: %s", e)

            # 404 「このオープンチャットのメンバーではありません」は
            # イベント処理中 (markAsRead 等) でも起こりうる。ポーリング側の
            # 404 リトライ (_on_polling_error) とは別経路なので、ここでも
            # 即座に監視対象から外して、同じチャットで毎回エラーが繰り返される
            # のを防ぐ。
            if getattr(e, "code", None) == 404 and chat_mid_for_error:
                logger.warning(
                    "[%s] Not a member (404) while handling event -- giving up on this chat",
                    chat_mid_for_error[:12],
                )
                self._give_up_on_chat(chat_mid_for_error)

    def _handle_message(self, data: SquareEventData, event: SquareEvent) -> None:
        """メッセージイベントを処理"""
        # デバッグ: メッセージ内容を表示
        logger.debug("[MSG] from=%s text=%s", data.sender_name, data.message_text[:30] if data.message_text else "(empty)")

        if not data.square_chat_mid or not data.message_text:
            logger.debug("[MSG] Skipped: chat_mid=%s text=%s", data.square_chat_mid, data.message_text)
            return
        if data.message_text and not data.thread_mid:
            # スレッド内メッセージの既読付けは markThreadsAsRead 等の別APIが
            # 必要で、まだ実機検証していない。誤って通常の markAsRead を
            # 叩くとエラーになりうるので、スレッドメッセージは一旦スキップする
            # (コマンド処理自体には影響しない)。
            try:
                self.client.square.markAsRead(data.square_chat_mid, data.message_id)
            except Exception as e:
                # 既読つけ損ねただけでコマンド処理自体は続行する
                logger.warning("[MSG] markAsRead failed: %s", e)

        # SquareMid を取得し、4階層コンテナ (OC -> Room -> Thread) を解決
        square_mid = self._fetch_square_mid(data.square_chat_mid)
        if not square_mid:
            logger.warning("[MSG] Could not get SquareMid for %s", data.square_chat_mid[:12])
            return

        space = self.get_space(square_mid)
        room = self.get_room(square_mid, data.square_chat_mid)
        thread = room.get_thread(data.thread_mid) if data.thread_mid else None

        # OpenChatSpace 内のメンバー台帳を更新
        space.members.increment_message_count(data.member_mid)

        # receiveMessage の sender_display_name はほぼ常に空なので、
        # 無ければ getSquareMember 経由で解決する。
        sender_name = self.resolve_member_name(data.member_mid, hint=data.sender_name)
        space.members.update_display_name(data.member_mid, sender_name)

        # リプライ参照用にキャッシュ (raw_event は !真理眼 などデバッグ用途で使う)
        self.remember_message(
            data.message_id,
            sender_mid=data.member_mid,
            sender_name=sender_name,
            text=data.message_text,
            square_mid=square_mid,
            chat_mid=data.square_chat_mid,
            thread_mid=data.thread_mid,
            raw_event=event,
        )

        # コンテキストを作成 (解決済み space / room / thread を注入)
        ctx = MessageContext(
            bot=self,
            chat_mid=data.square_chat_mid,
            square_mid=square_mid,
            sender_mid=data.member_mid,
            sender_name=sender_name,
            message_id=data.message_id,
            text=data.message_text,
            content_type=data.content_type or 0,
            mentions=data.mention_mids,
            reply_message_id=data.reply_message_id,
            thread_mid=data.thread_mid,
            _space=space,
            _room=room,
            _thread=thread,
            raw_event=event,
        )

        logger.debug("[MSG] Context created: text='%s' command='%s'", ctx.text, ctx.command)

        # モジュールにディスパッチ
        for module in self.modules:
            try:
                if module.on_message(ctx):
                    break  # 処理完了
            except Exception as e:
                logger.exception("Error in module %s: %s", module.name, e)

    def _handle_read(self, data: SquareEventData, event: SquareEvent) -> None:
        """既読イベントを処理"""
        if not data.square_chat_mid:
            return

        square_mid = self.get_square_mid(data.square_chat_mid) or ""

        ctx = ReadContext(
            bot=self,
            chat_mid=data.square_chat_mid,
            square_mid=square_mid,
            reader_mid=data.member_mid,
            message_id=data.message_id,
        )

        for module in self.modules:
            try:
                module.on_read(ctx)
            except Exception as e:
                logger.exception("Error in module %s on_read: %s", module.name, e)

    def _handle_join(self, data: SquareEventData, event: SquareEvent) -> None:
        """入室イベントを処理"""
        # 入室したメンバー情報を取得
        # SquareEventData はメッセージ/既読イベント専用で、入室イベントの
        # フィールドは埋めないため、payload から直接読む（フィールド名は
        # 生成モデルの snake_case: notified_join_square_chat / joined_member 等）。
        chat_mid = None
        member_mid = None
        member_name = None

        if event.payload and event.payload.notified_join_square_chat:
            join_data = event.payload.notified_join_square_chat
            chat_mid = join_data.square_chat_mid
            if join_data.joined_member:
                member_mid = join_data.joined_member.square_member_mid
                member_name = join_data.joined_member.display_name

        if not member_mid or not chat_mid:
            return

        square_mid = self._fetch_square_mid(chat_mid)
        if not square_mid:
            return

        space = self.get_space(square_mid)
        room = self.get_room(square_mid, chat_mid)
        space.members.set_joined_at(member_mid)

        ctx = JoinContext(
            bot=self,
            chat_mid=chat_mid,
            square_mid=square_mid,
            member_mid=member_mid,
            member_name=member_name or "???",
            _space=space,
            _room=room,
        )

        for module in self.modules:
            try:
                module.on_join(ctx)
            except Exception as e:
                logger.exception("Error in module %s on_join: %s", module.name, e)

    def _handle_leave(self, data: SquareEventData, event: SquareEvent) -> None:
        """退室イベントを処理"""
        chat_mid = None
        member_mid = None
        member_name = None

        if event.payload and event.payload.notified_leave_square_chat:
            leave_data = event.payload.notified_leave_square_chat
            chat_mid = leave_data.square_chat_mid
            member_mid = leave_data.square_member_mid
            if leave_data.square_member:
                member_name = leave_data.square_member.display_name

        if not member_mid or not chat_mid:
            return

        square_mid = self.get_square_mid(chat_mid) or ""

        ctx = LeaveContext(
            bot=self,
            chat_mid=chat_mid,
            square_mid=square_mid,
            member_mid=member_mid,
            member_name=member_name or "???",
        )

        for module in self.modules:
            try:
                module.on_leave(ctx)
            except Exception as e:
                logger.exception("Error in module %s on_leave: %s", module.name, e)

    def _handle_raw_event(self, data: SquareEventData, event: SquareEvent) -> None:
        """
        RECEIVE_MESSAGE/既読/入室/退室 以外の全イベントを処理
        (receive_all_events=True のときだけ呼ばれる)。

        これらの型 (リアクション通知、メンバー情報更新通知 等) は
        SquareEventData.from_event() が個別にパースしていないので
        square_chat_mid 等が None のことが多い。詳細が必要なモジュールは
        ctx.raw_event.payload から直接見てもらう想定。
        """
        chat_mid = data.square_chat_mid or ""
        square_mid = (self.get_square_mid(chat_mid) if chat_mid else None) or data.square_mid or ""

        ctx = RawEventContext(
            bot=self,
            chat_mid=chat_mid,
            square_mid=square_mid,
            event_type=data.square_event_type,
            raw_event=event,
        )

        for module in self.modules:
            try:
                module.on_raw_event(ctx)
            except Exception as e:
                logger.exception("Error in module %s on_raw_event: %s", module.name, e)

    # ========== 起動 ==========

    def start(
        self,
        chat_mids: List[str],
        fetch_type: int = 2,
        receive_all_events: Optional[bool] = None,
    ) -> None:
        """
        Bot を開始

        Args:
            chat_mids: 監視するチャットMIDのリスト
            fetch_type: 1=Default, 2=Prefetch by Server (推奨)
            receive_all_events: 指定すると Bot(..., receive_all_events=...)
                (コンストラクタ側) の設定を上書きする。省略時はそちら任せ。
        """
        self.watched_chats = chat_mids
        self.started_at_ms = time.time() * 1000
        if receive_all_events is not None:
            self.receive_all_events = receive_all_events

        logger.info("Starting bot with %d chat(s) [Polling mode]...", len(chat_mids))
        self.client.start_polling(
            chat_mids,
            on_event=self._on_push_event,
            fetch_type=fetch_type,
            on_error=self._on_polling_error,
        )

        # 再起動通知の予約があれば送信
        self._check_restart_notice()

    def stop(self) -> None:
        """Bot を停止"""
        logger.info("Stopping bot...")
        self.client.stop_polling()

        # モジュールをアンロード
        for module in self.modules:
            try:
                module.on_unload()
            except Exception as e:
                logger.exception("Error unloading module %s: %s", module.name, e)

    # ========== 再起動通知 ==========

    _RESTART_NOTICE_FILE = "restart_notice.json"
    _DEFAULT_RESTART_MESSAGES = (
        "🤖 ボットが再起動しました！準備完了です。",
        "🚀 再起動完了！稼働を再開しました。",
        "✅ 正常に起動しました！コマンドを受け付けています。",
        "✨ ボットが起動しました！いつでも呼んでね！",
    )

    def schedule_restart_notice(
        self,
        chat_mid: str,
        sender_mid: str = "",
        message: Optional[str] = None,
    ) -> None:
        """
        再起動後に送信する起動完了通知を予約し永続化ファイルに保存する。
        """
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            notice_path = self.data_dir / self._RESTART_NOTICE_FILE
            data = {
                "chat_mid": chat_mid,
                "sender_mid": sender_mid,
                "message": message,
                "created_at": time.time(),
            }
            with open(notice_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info("Restart notice scheduled for %s", chat_mid[:12])
        except Exception as e:
            logger.warning("Failed to schedule restart notice: %s", e)

    def _check_restart_notice(self) -> None:
        """再起動通知が予約されていればバックグラウンドスレッドで送信する。"""
        notice_path = self.data_dir / self._RESTART_NOTICE_FILE
        if not notice_path.exists():
            return

        try:
            with open(notice_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.warning("Failed to read restart notice file: %s", e)
            try:
                notice_path.unlink(missing_ok=True)
            except Exception:
                pass
            return

        # 読み込めたらファイルは即座に削除（重複送信を防止）
        try:
            notice_path.unlink(missing_ok=True)
        except Exception as e:
            logger.warning("Failed to remove restart notice file: %s", e)

        chat_mid = data.get("chat_mid")
        if not chat_mid:
            return

        custom_message = data.get("message")
        send_text = custom_message if custom_message else random.choice(self._DEFAULT_RESTART_MESSAGES)

        def _worker():
            # ポーリング接続が安定するまで少し待つ
            time.sleep(2.0)
            try:
                self.client.square_helper.sendMessage(
                    squareChatMid=chat_mid,
                    text=send_text,
                    appendRandomId=True,
                )
                logger.info("Restart notification sent to %s: %s", chat_mid[:12], send_text)
            except Exception as e:
                logger.warning("Failed to send restart notification to %s: %s", chat_mid[:12], e)

        threading.Thread(target=_worker, daemon=True).start()
