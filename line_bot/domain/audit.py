# -*- coding: utf-8 -*-
"""
Audit log value objects for per-OpenChat operation traceability.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List


@dataclass(frozen=True)
class AuditEntry:
    """権限・設定変更の1件分の監査ログ"""

    timestamp: str
    actor_mid: str
    actor_name: str
    scope_kind: str
    scope_id: str
    action: str
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "actor_mid": self.actor_mid,
            "actor_name": self.actor_name,
            "scope_kind": self.scope_kind,
            "scope_id": self.scope_id,
            "action": self.action,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AuditEntry":
        return cls(
            timestamp=str(data.get("timestamp", "")),
            actor_mid=str(data.get("actor_mid", "")),
            actor_name=str(data.get("actor_name", "")),
            scope_kind=str(data.get("scope_kind", "oc")),
            scope_id=str(data.get("scope_id", "")),
            action=str(data.get("action", "")),
            detail=str(data.get("detail", "")),
        )


class AuditLog:
    """OC独立の監査ログバッファ（上限件数付き）"""

    MAX_ENTRIES = 100

    def __init__(self, entries: List[AuditEntry] | None = None, on_change=None):
        self._entries: List[AuditEntry] = list(entries or [])[-self.MAX_ENTRIES :]
        self._on_change = on_change

    def record(
        self,
        *,
        actor_mid: str,
        actor_name: str,
        scope_kind: str,
        scope_id: str,
        action: str,
        detail: str,
    ) -> AuditEntry:
        entry = AuditEntry(
            timestamp=datetime.now().isoformat(timespec="seconds"),
            actor_mid=actor_mid,
            actor_name=actor_name or actor_mid[:12],
            scope_kind=scope_kind,
            scope_id=scope_id,
            action=action,
            detail=detail,
        )
        self._entries.append(entry)
        if len(self._entries) > self.MAX_ENTRIES:
            self._entries = self._entries[-self.MAX_ENTRIES :]
        if self._on_change:
            self._on_change()
        return entry

    def recent(self, limit: int = 10) -> List[AuditEntry]:
        if limit <= 0:
            return []
        return list(reversed(self._entries[-limit:]))

    def to_list(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._entries]

    @classmethod
    def from_list(cls, raw: List[Dict[str, Any]] | None, on_change=None) -> "AuditLog":
        entries = [AuditEntry.from_dict(item) for item in (raw or []) if isinstance(item, dict)]
        return cls(entries=entries, on_change=on_change)
