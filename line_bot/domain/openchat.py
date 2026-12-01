# -*- coding: utf-8 -*-
"""
Nested OpenChat Domain Containers (Composite Hierarchy).

4階層の入れ子構造を第一級の OOP ドメインモデルとして表現する:
    GlobalScope (Bot全体)
      └── OpenChatSpace (SquareMid: s... / 1 OC = 1 独立コンテナ)
            └── ChatRoom (ChatMid: m... / メイントーク・サブトーク・OC内別トーク)
                  └── ChatThread (ThreadMid: t... / トーク内スレッド)

すべての階層ノードが ScopeNode を継承し、設定 (ScopedSettings) と
権限ポリシー (ScopedPolicy) を親から子へ自然に継承・局所上書きできる。
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .audit import AuditLog
from .guard import RuntimeGuard
from .ids import ChatMid, ScopeKind, ScopePath, SquareMid, ThreadMid
from .member import MemberDirectory
from .policy import (
    DEFAULT_PERMISSION_CATALOG,
    AuthResult,
    PermissionCatalog,
    Role,
    ScopedPolicy,
)
from .settings import (
    DEFAULT_SETTING_REGISTRY,
    ResolvedSetting,
    ScopedSettings,
    SettingRegistry,
)

# 既存ストレージのレガシーキーを新設定キーへ自動変換するマッピング
_LEGACY_SETTING_KEY_MAP = {
    "luka_mode": "luka.mode",
    "luka_auto_intervene": "luka.auto_intervene",
    "luka_thread_mid": "luka.thread_mid",
}


def _normalize_legacy_settings(raw: Dict[str, Any] | None) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    normalized: Dict[str, Any] = {}
    for k, v in raw.items():
        mapped = _LEGACY_SETTING_KEY_MAP.get(k, k)
        normalized[mapped] = v
    return normalized


class ScopeNode(ABC):
    """Global / OC / Room / Thread に共通する設定・権限スコープノード"""

    def __init__(
        self,
        *,
        scope_kind: ScopeKind,
        scope_id: str,
        parent: Optional["ScopeNode"] = None,
        setting_registry: SettingRegistry = DEFAULT_SETTING_REGISTRY,
        permission_catalog: PermissionCatalog = DEFAULT_PERMISSION_CATALOG,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.scope_kind = scope_kind
        self.scope_id = scope_id
        self.parent = parent
        self._on_change = on_change
        self.settings = ScopedSettings(
            scope_kind=scope_kind,
            scope_id=scope_id,
            parent=parent.settings if parent else None,
            registry=setting_registry,
            on_change=on_change,
        )
        self.policy = ScopedPolicy(
            scope_kind=scope_kind,
            scope_id=scope_id,
            parent=parent.policy if parent else None,
            catalog=permission_catalog,
            on_change=on_change,
        )

    @property
    @abstractmethod
    def global_scope(self) -> "GlobalScope":
        raise NotImplementedError

    @property
    @abstractmethod
    def space(self) -> Optional["OpenChatSpace"]:
        raise NotImplementedError

    @property
    def scope_path(self) -> ScopePath:
        return ScopePath()

    # ========== 設定アクセス ==========

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)

    def resolve_setting(self, key: str) -> ResolvedSetting:
        return self.settings.resolve(key)

    def set_setting(self, key: str, raw_value: Any) -> Any:
        return self.settings.set(key, raw_value)

    def unset_setting(self, key: str) -> bool:
        return self.settings.unset(key)

    def is_feature_enabled(self, feature_name: str) -> Tuple[bool, ScopeKind]:
        key = f"feature.{feature_name}"
        if self.settings.registry.get(key) is None:
            return True, ScopeKind.GLOBAL
        resolved = self.settings.resolve(key)
        return bool(resolved.value), resolved.source_scope

    # ========== 権限評価 ==========

    def get_member_role(self, member_mid: str) -> Role:
        if self.global_scope.is_global_admin(member_mid):
            return Role.OWNER
        oc = self.space
        if oc is None:
            return Role.MEMBER
        return oc.members.get_role(member_mid)

    def is_member_banned(self, member_mid: str) -> bool:
        if self.global_scope.is_global_admin(member_mid):
            return False
        if self.global_scope.is_global_banned(member_mid):
            return True
        oc = self.space
        if oc is None:
            return False
        return oc.members.get_role(member_mid) == Role.BANNED

    def authorize(
        self,
        member_mid: str,
        perm_key: str,
        *,
        feature: Optional[str] = None,
    ) -> AuthResult:
        """現在の階層ノード上で member_mid が perm_key を実行可能か判定する"""
        is_global_admin = self.global_scope.is_global_admin(member_mid)
        is_banned = self.is_member_banned(member_mid)
        role = self.get_member_role(member_mid)

        # feature が明示指定されていなければ権限カタログの紐付けを使う
        effective_feature = feature
        if effective_feature is None:
            spec = self.policy.catalog.get(perm_key)
            if spec is not None:
                effective_feature = spec.feature

        feature_state: Optional[Tuple[bool, ScopeKind]] = None
        if effective_feature:
            feature_state = self.is_feature_enabled(effective_feature)

        return self.policy.evaluate(
            member_mid=member_mid,
            role=role,
            perm_key=perm_key,
            is_global_admin=is_global_admin,
            is_banned=is_banned,
            feature_enabled=feature_state,
        )

    def effective_permissions(self, member_mid: str) -> Set[str]:
        return self.policy.effective_permissions(
            member_mid=member_mid,
            role=self.get_member_role(member_mid),
            is_global_admin=self.global_scope.is_global_admin(member_mid),
            is_banned=self.is_member_banned(member_mid),
        )

    # ========== 動的変更時の安全ガード ==========

    def validate_role_change(
        self,
        *,
        actor_mid: str,
        target_mid: str,
        new_role: Role,
    ) -> Tuple[bool, str]:
        """ロール変更時の階層保護チェック"""
        if self.global_scope.is_global_admin(actor_mid):
            return True, ""

        if new_role >= Role.OWNER:
            return False, "OWNER権限はグローバル管理者のみ付与できます。"

        actor_role = self.get_member_role(actor_mid)
        target_role = self.get_member_role(target_mid)

        if actor_mid == target_mid:
            return False, "自分自身のロールは変更できません。"

        if target_role >= actor_role:
            return False, "自分以上のロールを持つメンバーは変更できません。"

        if new_role >= actor_role:
            return False, "自分以上のロールを付与することはできません。"

        return True, ""

    def validate_permission_mutation(
        self,
        *,
        actor_mid: str,
        perm_pattern: str,
        target_mid: Optional[str] = None,
        target_role: Optional[Role] = None,
        is_grant_or_allow: bool = True,
    ) -> Tuple[bool, str]:
        """
        権限の動的編集 (!perm allow/deny/grant/revoke) に対する安全ガード:
          1. 権限昇格の防止: 実行者自身が持たない権限は他者へ付与できない
          2. オーナー専用権限の保護: owner_only 権限はOC設定から付与できない
          3. 上位者保護: 自分以上のロールを持つ対象は変更不可
          4. 自己ロックアウト防止: 自分自身から oc.perm.manage を剥奪できない
        """
        pattern = perm_pattern.strip().lower()
        if not self.policy.catalog.is_valid_pattern(pattern):
            return False, f"不明な権限キーです: {pattern}"

        if self.global_scope.is_global_admin(actor_mid):
            return True, ""

        expanded = self.policy.catalog.expand_pattern(pattern)
        if not expanded:
            return False, f"該当する権限キーがありません: {pattern}"

        # オーナー専用権限の付与を禁止
        if is_grant_or_allow:
            for key in expanded:
                spec = self.policy.catalog.get(key)
                if spec and spec.owner_only:
                    return False, f"オーナー専用権限 ({key}) は付与できません。"

        actor_role = self.get_member_role(actor_mid)

        # ユーザー対象チェック
        if target_mid is not None:
            if target_mid == actor_mid and not is_grant_or_allow:
                if "oc.perm.manage" in expanded:
                    return False, "自己ロックアウト防止のため、自分自身から oc.perm.manage は剥奪できません。"
            if target_mid != actor_mid:
                t_role = self.get_member_role(target_mid)
                if t_role >= actor_role:
                    return False, "自分以上のロールを持つメンバーの権限は変更できません。"

        # ロール対象チェック
        if target_role is not None:
            if target_role >= actor_role:
                return False, "自分以上のロールの権限定義は変更できません。"

        # 委譲上限チェック (実行者が保持していない権限は付与不可)
        if is_grant_or_allow:
            actor_perms = self.effective_permissions(actor_mid)
            missing = sorted(expanded - actor_perms)
            if missing:
                return (
                    False,
                    f"自身が持っていない権限は付与できません: {', '.join(missing[:3])}",
                )

        return True, ""


class GlobalScope(ScopeNode):
    """全OCの親となるグローバルスコープ"""

    def __init__(
        self,
        *,
        setting_registry: SettingRegistry = DEFAULT_SETTING_REGISTRY,
        permission_catalog: PermissionCatalog = DEFAULT_PERMISSION_CATALOG,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(
            scope_kind=ScopeKind.GLOBAL,
            scope_id="global",
            parent=None,
            setting_registry=setting_registry,
            permission_catalog=permission_catalog,
            on_change=on_change,
        )
        self._admins: Set[str] = set()
        self._banned_users: Set[str] = set()

    @property
    def global_scope(self) -> "GlobalScope":
        return self

    @property
    def space(self) -> Optional["OpenChatSpace"]:
        return None

    def is_global_admin(self, member_mid: str) -> bool:
        return member_mid in self._admins

    def add_global_admin(self, member_mid: str) -> None:
        if member_mid and member_mid not in self._admins:
            self._admins.add(member_mid)
            if self._on_change:
                self._on_change()

    def remove_global_admin(self, member_mid: str) -> bool:
        if member_mid in self._admins:
            self._admins.remove(member_mid)
            if self._on_change:
                self._on_change()
            return True
        return False

    def list_global_admins(self) -> List[str]:
        return sorted(self._admins)

    def is_global_banned(self, member_mid: str) -> bool:
        return member_mid in self._banned_users

    def add_global_ban(self, member_mid: str) -> None:
        if member_mid and member_mid not in self._banned_users:
            self._banned_users.add(member_mid)
            if self._on_change:
                self._on_change()

    def remove_global_ban(self, member_mid: str) -> bool:
        if member_mid in self._banned_users:
            self._banned_users.remove(member_mid)
            if self._on_change:
                self._on_change()
            return True
        return False

    def list_global_bans(self) -> List[str]:
        return sorted(self._banned_users)

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "admins": sorted(self._admins),
            "banned_users": sorted(self._banned_users),
        }
        if not self.settings.is_empty():
            data["settings"] = self.settings.to_dict()
        if not self.policy.is_empty():
            data["policy"] = self.policy.to_dict()
        return data

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        self._admins.clear()
        self._banned_users.clear()
        if not isinstance(data, dict):
            return
        self._admins = {str(x) for x in (data.get("admins") or []) if x}
        self._banned_users = {str(x) for x in (data.get("banned_users") or []) if x}
        self.settings.load_dict(_normalize_legacy_settings(data.get("settings")))
        self.policy.load_dict(data.get("policy"))


class ChatThread(ScopeNode):
    """トークルーム内のスレッド単位コンテナ (t始まり)"""

    def __init__(
        self,
        *,
        thread_mid: ThreadMid,
        room: "ChatRoom",
        name: Optional[str] = None,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.thread_mid = thread_mid
        self._room = room
        self.name = name
        super().__init__(
            scope_kind=ScopeKind.THREAD,
            scope_id=str(thread_mid),
            parent=room,
            setting_registry=room.settings.registry,
            permission_catalog=room.policy.catalog,
            on_change=on_change,
        )

    @property
    def room(self) -> "ChatRoom":
        return self._room

    @property
    def space(self) -> "OpenChatSpace":
        return self._room.space

    @property
    def global_scope(self) -> GlobalScope:
        return self._room.global_scope

    @property
    def scope_path(self) -> ScopePath:
        return ScopePath(
            square_mid=self.space.square_mid,
            chat_mid=self._room.chat_mid,
            thread_mid=self.thread_mid,
        )

    def is_empty(self) -> bool:
        return not self.name and self.settings.is_empty() and self.policy.is_empty()

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        if self.name:
            data["name"] = self.name
        if not self.settings.is_empty():
            data["settings"] = self.settings.to_dict()
        if not self.policy.is_empty():
            data["policy"] = self.policy.to_dict()
        return data

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        if not isinstance(data, dict):
            return
        self.name = data.get("name")
        self.settings.load_dict(_normalize_legacy_settings(data.get("settings")))
        self.policy.load_dict(data.get("policy"))


class ChatRoom(ScopeNode):
    """
    OpenChat 内の個別トークルーム / サブトークコンテナ (m始まり)。
    内部に任意個数の ChatThread (t始まり) を入れ子として保持する。
    """

    def __init__(
        self,
        *,
        chat_mid: ChatMid,
        space: "OpenChatSpace",
        name: Optional[str] = None,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.chat_mid = chat_mid
        self._space = space
        self.name = name
        super().__init__(
            scope_kind=ScopeKind.ROOM,
            scope_id=str(chat_mid),
            parent=space,
            setting_registry=space.settings.registry,
            permission_catalog=space.policy.catalog,
            on_change=on_change,
        )
        self._threads: Dict[str, ChatThread] = {}
        # メモリ上の部屋ローカル状態（既読チェックポイント等）
        self.runtime_state: Dict[str, Any] = {}

    @property
    def space(self) -> "OpenChatSpace":
        return self._space

    @property
    def global_scope(self) -> GlobalScope:
        return self._space.global_scope

    @property
    def scope_path(self) -> ScopePath:
        return ScopePath(
            square_mid=self._space.square_mid,
            chat_mid=self.chat_mid,
        )

    def get_thread(self, thread_mid: str | ThreadMid) -> ChatThread:
        tmid = thread_mid if isinstance(thread_mid, ThreadMid) else ThreadMid(thread_mid)
        key = str(tmid)
        thread = self._threads.get(key)
        if thread is None:
            thread = ChatThread(
                thread_mid=tmid,
                room=self,
                on_change=self._on_change,
            )
            self._threads[key] = thread
        return thread

    def list_threads(self) -> List[ChatThread]:
        return list(self._threads.values())

    def set_name(self, name: Optional[str]) -> None:
        if self.name != name:
            self.name = name
            if self._on_change:
                self._on_change()

    def is_empty(self) -> bool:
        has_threads = any(not t.is_empty() for t in self._threads.values())
        return not self.name and self.settings.is_empty() and self.policy.is_empty() and not has_threads

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        if self.name:
            data["name"] = self.name
        if not self.settings.is_empty():
            data["settings"] = self.settings.to_dict()
        if not self.policy.is_empty():
            data["policy"] = self.policy.to_dict()
        threads_dict = {
            tmid: thread.to_dict()
            for tmid, thread in self._threads.items()
            if not thread.is_empty()
        }
        if threads_dict:
            data["threads"] = threads_dict
        return data

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        self._threads.clear()
        if not isinstance(data, dict):
            return
        self.name = data.get("name")
        self.settings.load_dict(_normalize_legacy_settings(data.get("settings")))
        self.policy.load_dict(data.get("policy"))
        for tmid_raw, tdata in (data.get("threads") or {}).items():
            try:
                tmid = ThreadMid(str(tmid_raw))
            except ValueError:
                continue
            thread = ChatThread(thread_mid=tmid, room=self, on_change=self._on_change)
            thread.load_dict(tdata)
            self._threads[str(tmid)] = thread


class OpenChatSpace(ScopeNode):
    """
    1つの OpenChat (SquareMid) につき1つ生成される独立ドメインコンテナ。

    そのOCに関する権限ポリシー・設定・トークルーム(サブトーク含む)・スレッド・
    メンバー台帳・レート制限状態・監査ログをすべてカプセル化する。
    """

    SCHEMA_VERSION = 2

    def __init__(
        self,
        *,
        square_mid: SquareMid,
        global_scope: GlobalScope,
        name: Optional[str] = None,
        on_change: Optional[Callable[["OpenChatSpace"], None]] = None,
    ) -> None:
        self.square_mid = square_mid
        self._global_scope = global_scope
        self.name = name
        self.lock = threading.RLock()
        self._space_on_change = on_change
        self._suspend_notifications = False

        super().__init__(
            scope_kind=ScopeKind.OC,
            scope_id=str(square_mid),
            parent=global_scope,
            setting_registry=global_scope.settings.registry,
            permission_catalog=global_scope.policy.catalog,
            on_change=self._mark_dirty,
        )

        self.members = MemberDirectory(on_change=self._mark_dirty)
        self.guard = RuntimeGuard()
        self.audit = AuditLog(on_change=self._mark_dirty)
        self._rooms: Dict[str, ChatRoom] = {}

    def _mark_dirty(self) -> None:
        if not self._suspend_notifications and self._space_on_change:
            self._space_on_change(self)

    @property
    def global_scope(self) -> GlobalScope:
        return self._global_scope

    @property
    def space(self) -> "OpenChatSpace":
        return self

    @property
    def scope_path(self) -> ScopePath:
        return ScopePath(square_mid=self.square_mid)

    def get_room(self, chat_mid: str | ChatMid) -> ChatRoom:
        """配下のトークルーム / サブトークコンテナを取得（未登録なら生成）"""
        cmid = chat_mid if isinstance(chat_mid, ChatMid) else ChatMid(chat_mid)
        key = str(cmid)
        with self.lock:
            room = self._rooms.get(key)
            if room is None:
                room = ChatRoom(
                    chat_mid=cmid,
                    space=self,
                    on_change=self._mark_dirty,
                )
                self._rooms[key] = room
            return room

    def list_rooms(self) -> List[ChatRoom]:
        with self.lock:
            return list(self._rooms.values())

    def resolve_scope(
        self,
        chat_mid: Optional[str | ChatMid] = None,
        thread_mid: Optional[str | ThreadMid] = None,
    ) -> ScopeNode:
        """
        イベント発生位置に対応する最深の ScopeNode を返す:
            thread_mid あり -> ChatThread
            chat_mid のみ   -> ChatRoom
            どちらもなし    -> OpenChatSpace
        """
        if not chat_mid:
            return self
        room = self.get_room(chat_mid)
        if thread_mid:
            return room.get_thread(thread_mid)
        return room

    def set_name(self, name: Optional[str]) -> None:
        if self.name != name:
            self.name = name
            self._mark_dirty()

    # ========== プリセット一括適用 ==========

    def apply_preset(self, preset_name: str, *, actor_mid: str, actor_name: str) -> str:
        """このOCコンテナに推奨運用プリセットを適用する"""
        key = preset_name.strip().lower()
        presets = {
            "strict": {
                "label": "厳格モード (荒らし対策強化)",
                "settings": {
                    "ban.delete_message": True,
                    "ban.kick": True,
                    "rate.enabled": True,
                    "rate.max_commands": 2,
                    "rate.window_seconds": 10,
                    "rate.cooldown_seconds": 120,
                    "rate.auto_mute": True,
                    "policy.silent_on_deny": True,
                },
                "role_revokes": {
                    Role.MEMBER: ["common.make", "luka.chat"],
                },
                "role_grants": {},
            },
            "normal": {
                "label": "標準モード (バランス運用)",
                "settings": {
                    "ban.delete_message": True,
                    "ban.kick": False,
                    "rate.enabled": True,
                    "rate.max_commands": 3,
                    "rate.window_seconds": 10,
                    "rate.cooldown_seconds": 60,
                    "rate.auto_mute": False,
                    "policy.silent_on_deny": False,
                },
                "role_revokes": {},
                "role_grants": {},
            },
            "relaxed": {
                "label": "身内・開放モード (制限緩和)",
                "settings": {
                    "ban.delete_message": True,
                    "ban.kick": False,
                    "rate.enabled": False,
                    "policy.silent_on_deny": False,
                },
                "role_revokes": {},
                "role_grants": {
                    Role.TRUSTED: ["chat.all_mention", "luka.reset"],
                },
            },
        }
        if key not in presets:
            raise ValueError(f"不明なプリセットです: {preset_name} (利用可能: strict / normal / relaxed)")

        spec = presets[key]
        with self.lock:
            self._suspend_notifications = True
            try:
                for skey, sval in spec["settings"].items():
                    self.settings.set(skey, sval)
                self.policy.reset_roles()
                for role, perms in spec["role_grants"].items():
                    for perm in perms:
                        self.policy.grant_role(role, perm)
                for role, perms in spec["role_revokes"].items():
                    for perm in perms:
                        self.policy.revoke_role(role, perm)
                self.audit.record(
                    actor_mid=actor_mid,
                    actor_name=actor_name,
                    scope_kind=ScopeKind.OC.value,
                    scope_id=str(self.square_mid),
                    action="preset.apply",
                    detail=f"preset={key}",
                )
            finally:
                self._suspend_notifications = False
            self._mark_dirty()
        return spec["label"]

    # ========== シリアライズ (v1/v2 互換) ==========

    def to_dict(self) -> Dict[str, Any]:
        with self.lock:
            data: Dict[str, Any] = {
                "schema_version": self.SCHEMA_VERSION,
                "square_mid": str(self.square_mid),
                "users": self.members.to_dict(),
                "settings": self.settings.to_dict(),
            }
            if self.name:
                data["name"] = self.name
            if not self.policy.is_empty():
                data["policy"] = self.policy.to_dict()
            rooms_dict = {
                cmid: room.to_dict()
                for cmid, room in self._rooms.items()
                if not room.is_empty()
            }
            if rooms_dict:
                data["rooms"] = rooms_dict
            audit_list = self.audit.to_list()
            if audit_list:
                data["audit"] = audit_list
            return data

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        with self.lock:
            self._suspend_notifications = True
            try:
                self._rooms.clear()
                if not isinstance(data, dict):
                    return
                self.name = data.get("name")
                self.members.load_dict(data.get("users"))
                self.settings.load_dict(_normalize_legacy_settings(data.get("settings")))
                self.policy.load_dict(data.get("policy"))
                self.audit = AuditLog.from_list(data.get("audit"), on_change=self._mark_dirty)

                for cmid_raw, rdata in (data.get("rooms") or {}).items():
                    try:
                        cmid = ChatMid(str(cmid_raw))
                    except ValueError:
                        continue
                    room = ChatRoom(chat_mid=cmid, space=self, on_change=self._mark_dirty)
                    room.load_dict(rdata)
                    self._rooms[str(cmid)] = room
            finally:
                self._suspend_notifications = False
