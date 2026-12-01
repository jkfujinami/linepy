# -*- coding: utf-8 -*-
"""
Storage compatibility layer for LINE OC Bot.

実体は domain/ (GlobalScope, OpenChatSpace, ChatRoom) と
infra/repository.py (OpenChatRepository, GlobalRepository) に集約されている。
既存の参照コード・テストを壊さないためのファサードを提供する。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from line_bot.domain.ids import ChatMid, SquareMid
from line_bot.domain.openchat import ChatRoom, GlobalScope, OpenChatSpace
from line_bot.domain.policy import Role
from line_bot.infra.repository import GlobalRepository, OpenChatRepository


class ChatStorage:
    """ChatRoom (部屋コンテナ) への互換ファサード"""

    def __init__(
        self,
        chat_mid: str,
        data_dir: Path,
        *,
        room: Optional[ChatRoom] = None,
    ) -> None:
        self.chat_mid = chat_mid
        self.file_path = Path(data_dir) / "chats" / f"{chat_mid}.json"
        self._room = room
        self._fallback: Dict[str, Any] = {}

    def get_setting(self, key: str, default: Any = None) -> Any:
        if self._room is not None:
            return self._room.get_setting(key, default)
        return self._fallback.get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        if self._room is not None:
            self._room.settings.set_raw(key, value)
        else:
            self._fallback[key] = value


class SquareStorage:
    """OpenChatSpace (OC独立コンテナ) への互換ファサード"""

    def __init__(
        self,
        square_mid: str,
        data_dir: Path,
        *,
        space: Optional[OpenChatSpace] = None,
    ) -> None:
        self.square_mid = square_mid
        self.file_path = Path(data_dir) / "squares" / f"{square_mid}.json"
        if space is None:
            global_repo = GlobalRepository(Path(data_dir))
            oc_repo = OpenChatRepository(Path(data_dir), global_repo.scope)
            space = oc_repo.get_space(SquareMid(square_mid))
        self._space = space

    @property
    def space(self) -> OpenChatSpace:
        return self._space

    def get_user(self, user_mid: str) -> dict:
        return self._space.members.get_or_create(user_mid).to_dict()

    def get_role(self, user_mid: str) -> Role:
        return self._space.members.get_role(user_mid)

    def set_role(self, user_mid: str, role: Role) -> None:
        self._space.members.set_role(user_mid, role)

    def has_permission(self, user_mid: str, required: Role) -> bool:
        return self._space.members.get_role(user_mid) >= required

    def update_display_name(self, user_mid: str, name: str) -> None:
        self._space.members.update_display_name(user_mid, name)

    def increment_message_count(self, user_mid: str) -> int:
        return self._space.members.increment_message_count(user_mid)

    def get_message_count(self, user_mid: str) -> int:
        rec = self._space.members.get(user_mid)
        return rec.message_count if rec else 0

    def set_joined_at(self, user_mid: str) -> None:
        self._space.members.set_joined_at(user_mid)

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self._space.get_setting(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._space.settings.set_raw(key, value)

    def get_user_count(self) -> int:
        return self._space.members.count()

    def get_all_users(self) -> Dict[str, dict]:
        return self._space.members.to_dict()


class GlobalStorage:
    """GlobalScope (全体コンテナ) への互換ファサード"""

    def __init__(
        self,
        data_dir: Path,
        *,
        scope: Optional[GlobalScope] = None,
    ) -> None:
        self.file_path = Path(data_dir) / "global.json"
        if scope is None:
            repo = GlobalRepository(Path(data_dir))
            scope = repo.scope
        self._scope = scope

    @property
    def scope(self) -> GlobalScope:
        return self._scope

    def is_global_banned(self, user_mid: str) -> bool:
        return self._scope.is_global_banned(user_mid)

    def add_global_ban(self, user_mid: str) -> None:
        self._scope.add_global_ban(user_mid)

    def remove_global_ban(self, user_mid: str) -> None:
        self._scope.remove_global_ban(user_mid)

    def is_global_admin(self, user_mid: str) -> bool:
        return self._scope.is_global_admin(user_mid)

    def add_global_admin(self, user_mid: str) -> None:
        self._scope.add_global_admin(user_mid)


__all__ = [
    "Role",
    "ChatStorage",
    "SquareStorage",
    "GlobalStorage",
    "ChatMid",
]
