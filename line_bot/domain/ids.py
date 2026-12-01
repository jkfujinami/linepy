# -*- coding: utf-8 -*-
"""
Domain Identifiers & Scope Path Value Objects for LINE OC Bot.

LINE Square の4階層構造を型安全に表現する:
    Global -> SquareMid (s...) -> ChatMid (m...) -> ThreadMid (t...)

chat_mid と square_mid の取り違えによるストレージ汚染を構造的に防止する。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ScopeKind(str, Enum):
    """設定・権限コンテナの階層種別"""

    GLOBAL = "global"
    OC = "oc"
    ROOM = "room"
    THREAD = "thread"

    @property
    def label(self) -> str:
        labels = {
            ScopeKind.GLOBAL: "全体(default)",
            ScopeKind.OC: "OC",
            ScopeKind.ROOM: "トーク",
            ScopeKind.THREAD: "スレッド",
        }
        return labels[self]


class InvalidMidError(ValueError):
    """MID の種別・形式が不正な場合に送出される例外"""


class _TypedMid(str):
    """プレフィックス検証付きの型付き MID 基底クラス"""

    _allowed_prefixes: tuple[str, ...] = ()
    _kind_name: str = "MID"

    def __new__(cls, value: str) -> "_TypedMid":
        if not isinstance(value, str):
            raise InvalidMidError(f"{cls._kind_name} must be str, got {type(value).__name__}")
        cleaned = value.strip()
        if not cleaned:
            raise InvalidMidError(f"{cls._kind_name} must not be empty")
        if cls._allowed_prefixes and not cleaned.startswith(cls._allowed_prefixes):
            expected = "/".join(repr(p) for p in cls._allowed_prefixes)
            raise InvalidMidError(
                f"Invalid {cls._kind_name} {cleaned!r}: expected prefix {expected}"
            )
        return super().__new__(cls, cleaned)

    @property
    def short(self) -> str:
        return self[:12]


class SquareMid(_TypedMid):
    """OpenChat (Square) 固有ID (s始まり)"""

    _allowed_prefixes = ("s",)
    _kind_name = "SquareMid"


class ChatMid(_TypedMid):
    """OpenChat 内のトークルーム / サブトーク固有ID (m始まり)"""

    _allowed_prefixes = ("m",)
    _kind_name = "ChatMid"


class ThreadMid(_TypedMid):
    """トーク内のスレッド固有ID (t始まり)"""

    _allowed_prefixes = ("t",)
    _kind_name = "ThreadMid"


class MemberMid(_TypedMid):
    """メンバーID (SquareMemberMid: p始まり / LINE UserMid: u始まり)"""

    _allowed_prefixes = ("p", "u")
    _kind_name = "MemberMid"


@dataclass(frozen=True)
class ScopePath:
    """イベントが発生した階層位置を表す不変パス"""

    square_mid: Optional[SquareMid] = None
    chat_mid: Optional[ChatMid] = None
    thread_mid: Optional[ThreadMid] = None

    @property
    def kind(self) -> ScopeKind:
        if self.thread_mid is not None:
            return ScopeKind.THREAD
        if self.chat_mid is not None:
            return ScopeKind.ROOM
        if self.square_mid is not None:
            return ScopeKind.OC
        return ScopeKind.GLOBAL

    @property
    def leaf_id(self) -> str:
        if self.thread_mid is not None:
            return str(self.thread_mid)
        if self.chat_mid is not None:
            return str(self.chat_mid)
        if self.square_mid is not None:
            return str(self.square_mid)
        return "global"

    def __str__(self) -> str:
        parts = ["global"]
        if self.square_mid:
            parts.append(f"oc:{self.square_mid.short}")
        if self.chat_mid:
            parts.append(f"room:{self.chat_mid.short}")
        if self.thread_mid:
            parts.append(f"thread:{self.thread_mid.short}")
        return " / ".join(parts)
