# -*- coding: utf-8 -*-
"""
Per-OpenChat Member Directory Domain Model.

1つの OpenChat (Square) 内のメンバー情報と基本ロールをカプセル化する。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .policy import Role


@dataclass
class MemberRecord:
    """OC内の1メンバー分の台帳レコード"""

    mid: str
    role: Role = Role.MEMBER
    message_count: int = 0
    display_name: Optional[str] = None
    last_seen: Optional[str] = None
    joined_at: Optional[str] = None
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": int(self.role),
            "message_count": self.message_count,
            "display_name": self.display_name,
            "last_seen": self.last_seen,
            "joined_at": self.joined_at,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, mid: str, data: Dict[str, Any]) -> "MemberRecord":
        return cls(
            mid=mid,
            role=Role.from_value(data.get("role", Role.MEMBER)),
            message_count=int(data.get("message_count", 0) or 0),
            display_name=data.get("display_name"),
            last_seen=data.get("last_seen"),
            joined_at=data.get("joined_at"),
            notes=data.get("notes"),
        )


class MemberDirectory:
    """1つの OpenChatSpace が所有するメンバー台帳"""

    def __init__(
        self,
        records: Optional[Dict[str, MemberRecord]] = None,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self._records: Dict[str, MemberRecord] = dict(records or {})
        self._on_change = on_change

    def _notify(self) -> None:
        if self._on_change:
            self._on_change()

    def get(self, member_mid: str) -> Optional[MemberRecord]:
        return self._records.get(member_mid)

    def get_or_create(self, member_mid: str) -> MemberRecord:
        rec = self._records.get(member_mid)
        if rec is None:
            rec = MemberRecord(mid=member_mid)
            self._records[member_mid] = rec
            self._notify()
        return rec

    def get_role(self, member_mid: str) -> Role:
        rec = self._records.get(member_mid)
        return rec.role if rec is not None else Role.MEMBER

    def set_role(self, member_mid: str, role: Role) -> MemberRecord:
        rec = self.get_or_create(member_mid)
        if rec.role != role:
            rec.role = role
            self._notify()
        return rec

    def update_display_name(self, member_mid: str, name: str) -> None:
        if not name:
            return
        rec = self.get_or_create(member_mid)
        if rec.display_name != name:
            rec.display_name = name
            self._notify()

    def increment_message_count(self, member_mid: str) -> int:
        rec = self.get_or_create(member_mid)
        rec.message_count += 1
        rec.last_seen = datetime.now().isoformat()
        self._notify()
        return rec.message_count

    def set_joined_at(self, member_mid: str) -> None:
        rec = self.get_or_create(member_mid)
        if rec.joined_at is None:
            rec.joined_at = datetime.now().isoformat()
            self._notify()

    def list_by_role(self, role: Role) -> List[MemberRecord]:
        return [r for r in self._records.values() if r.role == role]

    def list_min_role(self, min_role: Role) -> List[MemberRecord]:
        return [r for r in self._records.values() if r.role >= min_role]

    def count(self) -> int:
        return len(self._records)

    def all_records(self) -> Dict[str, MemberRecord]:
        return dict(self._records)

    def to_dict(self) -> Dict[str, Dict[str, Any]]:
        return {mid: rec.to_dict() for mid, rec in self._records.items()}

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        self._records.clear()
        if not isinstance(data, dict):
            return
        for mid, raw in data.items():
            if isinstance(raw, dict):
                self._records[str(mid)] = MemberRecord.from_dict(str(mid), raw)
