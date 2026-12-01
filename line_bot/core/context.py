# -*- coding: utf-8 -*-
"""
Context module for LINE OC Bot.

イベントコンテキスト:
    GlobalScope -> OpenChatSpace (s...) -> ChatRoom (m...) -> ChatThread (t...)
    の解決済みスコープコンテナを保持し、権限判定と設定参照を一貫したAPIで提供する。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, List, Optional

from line_bot.domain.ids import ScopeKind
from line_bot.domain.openchat import (
    ChatRoom,
    ChatThread,
    OpenChatSpace,
    ScopeNode,
)
from line_bot.domain.policy import AuthResult, Role

if TYPE_CHECKING:
    from .bot import Bot


class _ScopeMixin:
    """コンテキスト共通の階層スコープ解決ミックスイン"""

    bot: "Bot"
    square_mid: str
    chat_mid: str
    thread_mid: Optional[str] = None
    _space: Optional[OpenChatSpace] = None
    _room: Optional[ChatRoom] = None
    _thread: Optional[ChatThread] = None

    @property
    def space(self) -> Optional[OpenChatSpace]:
        if self._space is not None:
            return self._space
        if self.bot is not None and self.square_mid and hasattr(self.bot, "get_space"):
            try:
                self._space = self.bot.get_space(self.square_mid)
            except Exception:
                return None
        return self._space

    @property
    def room(self) -> Optional[ChatRoom]:
        if self._room is not None:
            return self._room
        if self.bot is not None and self.square_mid and self.chat_mid and hasattr(self.bot, "get_room"):
            try:
                self._room = self.bot.get_room(self.square_mid, self.chat_mid)
            except Exception:
                return None
        elif self.space is not None and self.chat_mid:
            try:
                self._room = self.space.get_room(self.chat_mid)
            except Exception:
                return None
        return self._room

    @property
    def thread(self) -> Optional[ChatThread]:
        if self._thread is not None:
            return self._thread
        tmid = getattr(self, "thread_mid", None)
        if tmid and self.room is not None:
            try:
                self._thread = self.room.get_thread(tmid)
            except Exception:
                return None
        return self._thread

    @property
    def scope(self) -> Optional[ScopeNode]:
        """現在のイベントが属する最深の ScopeNode (Thread > Room > OC > Global)"""
        if self.thread is not None:
            return self.thread
        if self.room is not None:
            return self.room
        if self.space is not None:
            return self.space
        if self.bot is not None and hasattr(self.bot, "global_scope"):
            return self.bot.global_scope
        return None

    def get_setting(self, key: str, default: Any = None) -> Any:
        node = self.scope
        if node is not None:
            return node.get_setting(key, default)
        return default

    def is_feature_enabled(self, feature_name: str) -> bool:
        node = self.scope
        if node is not None:
            enabled, _ = node.is_feature_enabled(feature_name)
            return enabled
        return True


@dataclass
class MessageContext(_ScopeMixin):
    """
    メッセージイベントのコンテキスト。

    各モジュールに渡される、メッセージ情報・階層コンテナ(space/room/thread)・
    権限判定(authorize / require_permission)・設定参照(get_setting)を提供する。
    """

    # Bot参照
    bot: "Bot" = field(repr=False)

    # 基本情報
    chat_mid: str = ""
    square_mid: str = ""
    sender_mid: str = ""
    sender_name: str = ""
    message_id: str = ""
    text: str = ""
    content_type: int = 0
    reply_message_id: Optional[str] = None
    thread_mid: Optional[str] = None
    mentions: Optional[List[Any]] = None

    # 解決済みドメインコンテナ（未指定時はプロパティ経由で遅延解決）
    _space: Optional[OpenChatSpace] = field(default=None, repr=False)
    _room: Optional[ChatRoom] = field(default=None, repr=False)
    _thread: Optional[ChatThread] = field(default=None, repr=False)

    # 生データ
    raw_event: Any = field(default=None, repr=False)

    RES_TEXT = "‎"

    # ========== 返信・送信 ==========

    def reply(self, text: str, append_id: bool = True) -> None:
        """返信を送信（ランダムID付き、スレッド内なら自動でスレッド宛てに切替）"""
        if self.thread_mid:
            self.bot.client.square_helper.sendThreadMessage(
                squareChatMid=self.chat_mid,
                threadMid=self.thread_mid,
                text=text,
                relatedMessageId=self.message_id,
                appendRandomId=append_id,
            )
            return

        self.bot.client.square_helper.sendMessage(
            squareChatMid=self.chat_mid,
            text=text,
            relatedMessageId=self.message_id,
            appendRandomId=append_id,
        )

    def send(self, text: str, append_id: bool = True) -> None:
        """メッセージを送信（返信なし、ランダムID付き、スレッド対応）"""
        if self.thread_mid:
            self.bot.client.square_helper.sendThreadMessage(
                squareChatMid=self.chat_mid,
                threadMid=self.thread_mid,
                text=text,
                appendRandomId=append_id,
            )
            return

        self.bot.client.square_helper.sendMessage(
            squareChatMid=self.chat_mid,
            text=text,
            appendRandomId=append_id,
        )

    # ========== 権限関連 (OC/Room/Thread 階層対応) ==========

    def is_global_admin(self) -> bool:
        if self.bot is not None and hasattr(self.bot, "global_storage"):
            return self.bot.global_storage.is_global_admin(self.sender_mid)
        if self.space is not None:
            return self.space.global_scope.is_global_admin(self.sender_mid)
        return False

    def get_role(self) -> Role:
        """送信者のロールを取得（SquareMid単位、グローバル管理者はOWNER扱い）"""
        if self.is_global_admin():
            return Role.OWNER
        if self.space is not None:
            return self.space.members.get_role(self.sender_mid)
        storage = self.bot.get_square_storage(self.square_mid)
        return storage.get_role(self.sender_mid)

    def authorize(self, perm_key: str, *, feature: Optional[str] = None) -> AuthResult:
        """
        現在の最深スコープ (Thread > Room > OC > Global) で
        perm_key の実行可否を評価する。
        """
        node = self.scope
        if node is not None:
            return node.authorize(self.sender_mid, perm_key, feature=feature)

        # モックBot等で ScopeNode が構築できないテスト用のフォールバック
        if self.is_global_admin():
            return AuthResult(True, perm_key, "グローバル管理者特権", ScopeKind.GLOBAL, "global_admin")
        from line_bot.domain.policy import DEFAULT_PERMISSION_CATALOG

        spec = DEFAULT_PERMISSION_CATALOG.get(perm_key)
        required = spec.default_min_role if spec else Role.OWNER
        allowed = self.has_permission(required)
        return AuthResult(
            allowed=allowed,
            permission=perm_key,
            reason="ロール権限" if allowed else f"権限不足 (必要: {perm_key})",
            source_scope=ScopeKind.OC,
            matched_rule="legacy_fallback",
        )

    def require_permission(
        self,
        perm_key: str,
        *,
        feature: Optional[str] = None,
        silent: Optional[bool] = None,
    ) -> bool:
        """
        権限を検証し、拒否時は OC/Room/Thread の policy.silent_on_deny に従って
        エラー返信または黙殺を行う。許可なら True、拒否なら False を返す。
        """
        result = self.authorize(perm_key, feature=feature)
        if result.allowed:
            return True

        is_silent = (
            silent
            if silent is not None
            else bool(self.get_setting("policy.silent_on_deny", False))
        )
        if not is_silent:
            self.reply(f"❌ {result.reason}")
        return False

    def has_permission(self, required: Role) -> bool:
        """互換API: 送信者が指定ロール以上を持っているか"""
        if self.is_global_admin():
            return True
        if self.space is not None:
            return self.space.members.get_role(self.sender_mid) >= required
        storage = self.bot.get_square_storage(self.square_mid)
        return storage.has_permission(self.sender_mid, required)

    def is_banned(self) -> bool:
        """送信者がBANされているか（Global BAN または OC BAN）"""
        if self.is_global_admin():
            return False
        if self.space is not None:
            return self.space.is_member_banned(self.sender_mid)
        if self.bot.global_storage.is_global_banned(self.sender_mid):
            return True
        return self.get_role() == Role.BANNED

    # ========== ユーティリティ ==========

    @property
    def is_text(self) -> bool:
        return self.content_type == 0

    @property
    def command(self) -> Optional[str]:
        if self.text and self.text.startswith("!"):
            parts = self.text[1:].split(maxsplit=1)
            return parts[0] if parts else None
        return None

    @property
    def command_args(self) -> str:
        if self.text and self.text.startswith("!"):
            parts = self.text[1:].split(maxsplit=1)
            return parts[1] if len(parts) > 1 else ""
        return ""

    @property
    def args(self) -> List[str]:
        if self.text and self.text.startswith("!"):
            parts = self.text[1:].split(maxsplit=1)
            if len(parts) > 1:
                return parts[1].split()
        return []


@dataclass
class ReadContext(_ScopeMixin):
    """既読イベントのコンテキスト"""

    bot: "Bot" = field(repr=False)
    chat_mid: str = ""
    square_mid: str = ""
    reader_mid: str = ""
    message_id: str = ""
    _space: Optional[OpenChatSpace] = field(default=None, repr=False)
    _room: Optional[ChatRoom] = field(default=None, repr=False)


@dataclass
class JoinContext(_ScopeMixin):
    """入室イベントのコンテキスト"""

    bot: "Bot" = field(repr=False)
    chat_mid: str = ""
    square_mid: str = ""
    member_mid: str = ""
    member_name: str = ""
    _space: Optional[OpenChatSpace] = field(default=None, repr=False)
    _room: Optional[ChatRoom] = field(default=None, repr=False)

    def send_welcome(self, text: str) -> None:
        self.bot.client.square_helper.sendMessage(
            squareChatMid=self.chat_mid,
            text=text,
            appendRandomId=True,
        )


@dataclass
class LeaveContext(_ScopeMixin):
    """退室イベントのコンテキスト"""

    bot: "Bot" = field(repr=False)
    chat_mid: str = ""
    square_mid: str = ""
    member_mid: str = ""
    member_name: str = ""
    _space: Optional[OpenChatSpace] = field(default=None, repr=False)
    _room: Optional[ChatRoom] = field(default=None, repr=False)


@dataclass
class RawEventContext(_ScopeMixin):
    """メッセージ/既読/入室/退室以外の SquareEvent コンテキスト"""

    bot: "Bot" = field(repr=False)
    chat_mid: str = ""
    square_mid: str = ""
    event_type: Optional[int] = None
    raw_event: Any = field(default=None, repr=False)
    _space: Optional[OpenChatSpace] = field(default=None, repr=False)
    _room: Optional[ChatRoom] = field(default=None, repr=False)
