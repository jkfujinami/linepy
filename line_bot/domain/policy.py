# -*- coding: utf-8 -*-
"""
Role & Nested Permission Policy Domain Model.

1つの OpenChat (OC) および配下のトークルーム / スレッドごとに
独立した PermissionPolicy (ScopedPolicy) を保持し、継承と上書きを行う。

評価順序 (決定論的):
    1. Global Admin -> 無条件許可
    2. Global BAN / OC BAN -> 無条件拒否
    3. 機能トグル (feature.<name>) -> 対象スコープから親へ解決し False なら拒否
    4. ユーザー個別オーバーライド (OC -> Room -> Thread の順で適用、同一階層では deny 優先)
    5. ロール権限束 (デフォルト権限束 -> OC -> Room -> Thread の順で grant/revoke 差分適用)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .ids import ScopeKind


class Role(IntEnum):
    """ユーザー基本ロール（既存JSON互換の数値体系を維持）"""

    BANNED = 0
    GUEST = 10
    MEMBER = 50
    TRUSTED = 70
    MODERATOR = 80
    ADMIN = 90
    OWNER = 100

    @classmethod
    def from_value(cls, value: int) -> "Role":
        try:
            return cls(int(value))
        except (ValueError, TypeError):
            return cls.MEMBER

    @classmethod
    def from_name(cls, name: str) -> Optional["Role"]:
        key = name.strip().lower()
        mapping = {
            "banned": cls.BANNED,
            "ban": cls.BANNED,
            "guest": cls.GUEST,
            "member": cls.MEMBER,
            "trusted": cls.TRUSTED,
            "mod": cls.MODERATOR,
            "moderator": cls.MODERATOR,
            "admin": cls.ADMIN,
            "owner": cls.OWNER,
        }
        return mapping.get(key)

    @property
    def short_name(self) -> str:
        return self.name.lower()

    @property
    def display_name(self) -> str:
        names = {
            Role.BANNED: "🚫 BAN",
            Role.GUEST: "👤 ゲスト",
            Role.MEMBER: "👥 メンバー",
            Role.TRUSTED: "⭐ 信頼済み",
            Role.MODERATOR: "🛡️ モデレーター",
            Role.ADMIN: "👑 管理者",
            Role.OWNER: "🏠 オーナー",
        }
        return names.get(self, "❓ 不明")


@dataclass(frozen=True)
class PermissionSpec:
    """操作権限キーのメタデータ"""

    key: str
    description: str
    default_min_role: Role
    feature: Optional[str] = None
    owner_only: bool = False


def matches_permission(pattern: str, target: str) -> bool:
    """権限キーのパターン一致判定（完全一致 / `*` / `prefix.*` に対応）"""
    if pattern == "*":
        return True
    if pattern == target:
        return True
    if pattern.endswith(".*"):
        prefix = pattern[:-1]  # "protection."
        return target.startswith(prefix)
    return False


class PermissionCatalog:
    """全権限キーの定義とロール別デフォルト権限束を管理するカタログ"""

    def __init__(self) -> None:
        self._specs: Dict[str, PermissionSpec] = {}
        self._register_defaults()

    def register(self, spec: PermissionSpec) -> None:
        self._specs[spec.key] = spec

    def get(self, key: str) -> Optional[PermissionSpec]:
        return self._specs.get(key)

    def exists(self, key: str) -> bool:
        return key in self._specs

    def is_valid_pattern(self, pattern: str) -> bool:
        if pattern == "*":
            return True
        if pattern in self._specs:
            return True
        if pattern.endswith(".*"):
            prefix = pattern[:-1]
            return any(k.startswith(prefix) for k in self._specs)
        return False

    def all_specs(self) -> List[PermissionSpec]:
        return list(self._specs.values())

    def all_keys(self) -> List[str]:
        return sorted(self._specs.keys())

    def default_permissions_for_role(self, role: Role) -> Set[str]:
        if role <= Role.BANNED:
            return set()
        return {
            spec.key
            for spec in self._specs.values()
            if role >= spec.default_min_role
        }

    def expand_pattern(self, pattern: str) -> Set[str]:
        """パターン文字列を該当する具象権限キー集合へ展開する"""
        return {k for k in self._specs if matches_permission(pattern, k)}

    def _register_defaults(self) -> None:
        defaults = [
            # --- 保護・モデレーション ---
            PermissionSpec("protection.status", "保護ステータス確認", Role.MEMBER, feature="protection"),
            PermissionSpec("protection.mute", "メンバーのミュート(BAN)", Role.MODERATOR, feature="protection"),
            PermissionSpec("protection.unmute", "メンバーのミュート解除", Role.MODERATOR, feature="protection"),
            PermissionSpec("protection.list", "ミュート一覧の確認", Role.MODERATOR, feature="protection"),
            # --- OC権限・設定管理 ---
            PermissionSpec("oc.status", "OCコンテナのステータス確認", Role.MODERATOR),
            PermissionSpec("oc.sync", "LINE管理者/副官のロール同期", Role.MEMBER, feature="role_sync"),
            PermissionSpec("oc.audit", "OCの権限・設定変更監査ログ閲覧", Role.ADMIN),
            PermissionSpec("oc.perm.view", "権限一覧・実効権限の確認", Role.MEMBER),
            PermissionSpec("oc.perm.role", "メンバーのロール変更", Role.MODERATOR),
            PermissionSpec("oc.perm.manage", "個別allow/deny・ロール権限束の動的編集", Role.ADMIN),
            PermissionSpec("oc.cfg.view", "設定値の確認", Role.MODERATOR),
            PermissionSpec("oc.cfg.manage", "OC/トーク/スレッド設定の動的変更", Role.ADMIN),
            # --- チャット運営・ユーティリティ ---
            PermissionSpec("chat.all_mention", "全メンバーへの分割メンション(!all)", Role.MODERATOR, feature="all_mention"),
            PermissionSpec("chat.pid", "メンション先のMID取得(!pid)", Role.MEMBER, feature="common"),
            PermissionSpec("chat.shinrigan", "生イベントJSONの取得(!真理眼)", Role.ADMIN),
            # --- ルカAI ---
            PermissionSpec("luka.chat", "ルカとの会話・メンション応答", Role.MEMBER, feature="luka"),
            PermissionSpec("luka.reset", "ルカの会話記憶リセット", Role.MODERATOR, feature="luka"),
            PermissionSpec("luka.config", "ルカのモード/自動介入切替", Role.ADMIN, feature="luka"),
            # --- 既読チェッカー ---
            PermissionSpec("rp.use", "既読チェッカーの利用(!rp)", Role.MEMBER, feature="read_checker"),
            # --- 汎用コマンド ---
            PermissionSpec("common.basic", "汎用コマンド(!ping/!hello/!ticket/!thread)", Role.MEMBER, feature="common"),
            PermissionSpec("common.make", "名言カード画像生成(!make)", Role.MEMBER, feature="make"),
            # --- OC参加 ---
            PermissionSpec("join.manage", "OC参加申請・監視追加(!join/!update/!pending)", Role.MODERATOR, feature="join"),
            # --- テスト・本人情報 ---
            PermissionSpec("test.basic", "動作確認・本人統計(!test/!myid/!stats)", Role.MEMBER, feature="test"),
            # --- グローバル / オーナー専用管理 ---
            PermissionSpec("admin.broadcast", "全監視OCへの一斉配信(!broadcast)", Role.ADMIN, owner_only=False),
            PermissionSpec("admin.joined", "監視中OCの一覧表示(!joined)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.send", "任意チャットへの直接送信(!send)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.metadata", "任意contentMetadata送信(!metadata)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.unknown", "バックグラウンドワーカー操作(!unknown)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.invurl", "招待リンク抽出(!invurl)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.restart", "Botプロセス再起動(!restart)", Role.OWNER, owner_only=True),
            PermissionSpec("admin.cross_oc", "全OC横断の設定・権限操作・リモート編集", Role.OWNER, owner_only=True),
        ]
        for spec in defaults:
            self.register(spec)


DEFAULT_PERMISSION_CATALOG = PermissionCatalog()


@dataclass(frozen=True)
class AuthResult:
    """権限チェックの判定結果"""

    allowed: bool
    permission: str
    reason: str
    source_scope: ScopeKind
    matched_rule: str

    def __bool__(self) -> bool:
        return self.allowed


class ScopedPolicy:
    """
    1つのスコープ階層 (Global / OC / Room / Thread) が所有する権限ポリシー差分。

    親スコープへの参照を持ち、ルートから葉に向かって継承・上書きを解決する。
    """

    def __init__(
        self,
        *,
        scope_kind: ScopeKind,
        scope_id: str,
        parent: Optional["ScopedPolicy"] = None,
        catalog: PermissionCatalog = DEFAULT_PERMISSION_CATALOG,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.scope_kind = scope_kind
        self.scope_id = scope_id
        self.parent = parent
        self.catalog = catalog
        self._on_change = on_change

        # このスコープ固有のロール権限差分 (Role -> Set[pattern])
        self._role_grants: Dict[Role, Set[str]] = {}
        self._role_revokes: Dict[Role, Set[str]] = {}

        # このスコープ固有のユーザー個別オーバーライド (member_mid -> Set[pattern])
        self._user_allows: Dict[str, Set[str]] = {}
        self._user_denies: Dict[str, Set[str]] = {}

    def _notify(self) -> None:
        if self._on_change:
            self._on_change()

    def _chain_from_root(self) -> List["ScopedPolicy"]:
        chain: List[ScopedPolicy] = []
        node: Optional[ScopedPolicy] = self
        while node is not None:
            chain.append(node)
            node = node.parent
        chain.reverse()
        return chain

    # ========== 変更操作 ==========

    def grant_role(self, role: Role, pattern: str) -> None:
        pattern = pattern.strip().lower()
        if not self.catalog.is_valid_pattern(pattern):
            raise ValueError(f"不明な権限キーです: {pattern}")
        self._role_grants.setdefault(role, set()).add(pattern)
        if role in self._role_revokes:
            self._role_revokes[role].discard(pattern)
            if not self._role_revokes[role]:
                del self._role_revokes[role]
        self._notify()

    def revoke_role(self, role: Role, pattern: str) -> None:
        pattern = pattern.strip().lower()
        if not self.catalog.is_valid_pattern(pattern):
            raise ValueError(f"不明な権限キーです: {pattern}")
        self._role_revokes.setdefault(role, set()).add(pattern)
        if role in self._role_grants:
            self._role_grants[role].discard(pattern)
            if not self._role_grants[role]:
                del self._role_grants[role]
        self._notify()

    def allow_user(self, member_mid: str, pattern: str) -> None:
        pattern = pattern.strip().lower()
        if not self.catalog.is_valid_pattern(pattern):
            raise ValueError(f"不明な権限キーです: {pattern}")
        self._user_allows.setdefault(member_mid, set()).add(pattern)
        if member_mid in self._user_denies:
            self._user_denies[member_mid].discard(pattern)
            if not self._user_denies[member_mid]:
                del self._user_denies[member_mid]
        self._notify()

    def deny_user(self, member_mid: str, pattern: str) -> None:
        pattern = pattern.strip().lower()
        if not self.catalog.is_valid_pattern(pattern):
            raise ValueError(f"不明な権限キーです: {pattern}")
        self._user_denies.setdefault(member_mid, set()).add(pattern)
        if member_mid in self._user_allows:
            self._user_allows[member_mid].discard(pattern)
            if not self._user_allows[member_mid]:
                del self._user_allows[member_mid]
        self._notify()

    def clear_user(self, member_mid: str, pattern: Optional[str] = None) -> bool:
        changed = False
        if pattern is None:
            if member_mid in self._user_allows:
                del self._user_allows[member_mid]
                changed = True
            if member_mid in self._user_denies:
                del self._user_denies[member_mid]
                changed = True
        else:
            p = pattern.strip().lower()
            if member_mid in self._user_allows and p in self._user_allows[member_mid]:
                self._user_allows[member_mid].discard(p)
                if not self._user_allows[member_mid]:
                    del self._user_allows[member_mid]
                changed = True
            if member_mid in self._user_denies and p in self._user_denies[member_mid]:
                self._user_denies[member_mid].discard(p)
                if not self._user_denies[member_mid]:
                    del self._user_denies[member_mid]
                changed = True
        if changed:
            self._notify()
        return changed

    def remove_role_rule(self, role: Role, pattern: str) -> bool:
        """指定ロール・パターンのローカル差分(grant/revoke両方)のみを削除する"""
        p = pattern.strip().lower()
        changed = False
        if role in self._role_grants and p in self._role_grants[role]:
            self._role_grants[role].discard(p)
            if not self._role_grants[role]:
                del self._role_grants[role]
            changed = True
        if role in self._role_revokes and p in self._role_revokes[role]:
            self._role_revokes[role].discard(p)
            if not self._role_revokes[role]:
                del self._role_revokes[role]
            changed = True
        if changed:
            self._notify()
        return changed

    def reset_roles(self) -> None:
        if self._role_grants or self._role_revokes:
            self._role_grants.clear()
            self._role_revokes.clear()
            self._notify()

    def reset_all(self) -> None:
        if self._role_grants or self._role_revokes or self._user_allows or self._user_denies:
            self._role_grants.clear()
            self._role_revokes.clear()
            self._user_allows.clear()
            self._user_denies.clear()
            self._notify()

    # ========== 参照・評価 ==========

    def is_empty(self) -> bool:
        return not (
            self._role_grants or self._role_revokes or self._user_allows or self._user_denies
        )

    def get_user_overrides_local(self, member_mid: str) -> Tuple[Set[str], Set[str]]:
        return (
            set(self._user_allows.get(member_mid, set())),
            set(self._user_denies.get(member_mid, set())),
        )

    def get_user_overrides_chain(
        self, member_mid: str
    ) -> List[Tuple[ScopeKind, Set[str], Set[str]]]:
        result = []
        for node in self._chain_from_root():
            allows = set(node._user_allows.get(member_mid, set()))
            denies = set(node._user_denies.get(member_mid, set()))
            if allows or denies:
                result.append((node.scope_kind, allows, denies))
        return result

    def role_delta_summary(self) -> Dict[Role, Tuple[Set[str], Set[str]]]:
        roles = set(self._role_grants.keys()) | set(self._role_revokes.keys())
        return {
            r: (set(self._role_grants.get(r, set())), set(self._role_revokes.get(r, set())))
            for r in sorted(roles)
        }

    def evaluate(
        self,
        *,
        member_mid: str,
        role: Role,
        perm_key: str,
        is_global_admin: bool = False,
        is_banned: bool = False,
        feature_enabled: Optional[Tuple[bool, ScopeKind]] = None,
    ) -> AuthResult:
        """
        指定メンバーが現在のスコープで perm_key を実行できるか決定論的に判定する。
        """
        perm_key = perm_key.strip().lower()

        # 1. Global Owner は無条件許可
        if is_global_admin:
            return AuthResult(
                allowed=True,
                permission=perm_key,
                reason="グローバル管理者特権",
                source_scope=ScopeKind.GLOBAL,
                matched_rule="global_admin",
            )

        # 2. BAN 判定
        if is_banned or role <= Role.BANNED:
            return AuthResult(
                allowed=False,
                permission=perm_key,
                reason="BAN(ミュート)中のため実行できません",
                source_scope=ScopeKind.OC,
                matched_rule="banned",
            )

        # 3. 機能スイッチ判定 (Room / Thread / OC で機能が OFF なら拒否)
        if feature_enabled is not None:
            enabled, src_scope = feature_enabled
            if not enabled:
                return AuthResult(
                    allowed=False,
                    permission=perm_key,
                    reason=f"この{src_scope.label}では該当機能が無効化されています",
                    source_scope=src_scope,
                    matched_rule=f"feature_disabled@{src_scope.value}",
                )

        # オーナー専用権限は OC 内設定での誤昇格を防ぐ
        spec = self.catalog.get(perm_key)
        if spec and spec.owner_only and role < Role.OWNER:
            return AuthResult(
                allowed=False,
                permission=perm_key,
                reason="Botオーナー専用コマンドです",
                source_scope=ScopeKind.GLOBAL,
                matched_rule="owner_only",
            )

        chain = self._chain_from_root()

        # 4. ユーザー個別オーバーライド（上位 -> 下位で適用、下位スコープが上位を上書き）
        # 同一スコープ内では deny が allow に優先する
        user_decision: Optional[Tuple[bool, ScopeKind, str]] = None
        for node in chain:
            denies = node._user_denies.get(member_mid)
            allows = node._user_allows.get(member_mid)
            matched_deny = next((p for p in (denies or ()) if matches_permission(p, perm_key)), None)
            if matched_deny is not None:
                user_decision = (False, node.scope_kind, f"user_deny:{matched_deny}")
                continue
            matched_allow = next((p for p in (allows or ()) if matches_permission(p, perm_key)), None)
            if matched_allow is not None:
                user_decision = (True, node.scope_kind, f"user_allow:{matched_allow}")

        if user_decision is not None:
            allowed, src_scope, rule = user_decision
            reason = (
                f"{src_scope.label}の個別許可({rule})"
                if allowed
                else f"{src_scope.label}の個別制限により実行できません"
            )
            return AuthResult(
                allowed=allowed,
                permission=perm_key,
                reason=reason,
                source_scope=src_scope,
                matched_rule=rule,
            )

        # 5. ロール既定 + 各階層の role_grants / role_revokes（上位 -> 下位で差分適用）
        allowed = perm_key in self.catalog.default_permissions_for_role(role)
        src_scope = ScopeKind.GLOBAL
        matched_rule = f"default_role:{role.short_name}"

        for node in chain:
            grants = node._role_grants.get(role)
            revokes = node._role_revokes.get(role)

            matched_grant = next((p for p in (grants or ()) if matches_permission(p, perm_key)), None)
            if matched_grant is not None:
                allowed = True
                src_scope = node.scope_kind
                matched_rule = f"role_grant:{role.short_name}:{matched_grant}"

            # 同一階層では revoke を優先
            matched_revoke = next((p for p in (revokes or ()) if matches_permission(p, perm_key)), None)
            if matched_revoke is not None:
                allowed = False
                src_scope = node.scope_kind
                matched_rule = f"role_revoke:{role.short_name}:{matched_revoke}"

        if allowed:
            return AuthResult(
                allowed=True,
                permission=perm_key,
                reason=f"ロール権限({role.short_name})",
                source_scope=src_scope,
                matched_rule=matched_rule,
            )

        min_role_hint = spec.default_min_role.display_name if spec else "上位権限"
        return AuthResult(
            allowed=False,
            permission=perm_key,
            reason=f"権限が不足しています (必要: {perm_key} / 既定: {min_role_hint})",
            source_scope=src_scope,
            matched_rule=matched_rule,
        )

    def effective_permissions(
        self,
        *,
        member_mid: str,
        role: Role,
        is_global_admin: bool = False,
        is_banned: bool = False,
    ) -> Set[str]:
        """対象メンバーがこのスコープで実行可能な全権限キー集合を返す"""
        if is_global_admin:
            return set(self.catalog.all_keys())
        if is_banned or role <= Role.BANNED:
            return set()
        return {
            key
            for key in self.catalog.all_keys()
            if self.evaluate(
                member_mid=member_mid,
                role=role,
                perm_key=key,
                is_global_admin=False,
                is_banned=False,
            ).allowed
        }

    # ========== シリアライズ ==========

    def to_dict(self) -> Dict[str, object]:
        data: Dict[str, object] = {}
        if self._role_grants:
            data["role_grants"] = {
                role.short_name: sorted(perms) for role, perms in self._role_grants.items() if perms
            }
        if self._role_revokes:
            data["role_revokes"] = {
                role.short_name: sorted(perms) for role, perms in self._role_revokes.items() if perms
            }
        if self._user_allows:
            data["user_allows"] = {
                mid: sorted(perms) for mid, perms in self._user_allows.items() if perms
            }
        if self._user_denies:
            data["user_denies"] = {
                mid: sorted(perms) for mid, perms in self._user_denies.items() if perms
            }
        return data

    def load_dict(self, data: Dict[str, object] | None) -> None:
        """永続データから復元（通知コールバックは発火しない）"""
        self._role_grants.clear()
        self._role_revokes.clear()
        self._user_allows.clear()
        self._user_denies.clear()
        if not isinstance(data, dict):
            return

        for role_name, perms in (data.get("role_grants") or {}).items():
            role = Role.from_name(str(role_name))
            if role is not None and isinstance(perms, Iterable):
                self._role_grants[role] = {str(p).lower() for p in perms}

        for role_name, perms in (data.get("role_revokes") or {}).items():
            role = Role.from_name(str(role_name))
            if role is not None and isinstance(perms, Iterable):
                self._role_revokes[role] = {str(p).lower() for p in perms}

        for mid, perms in (data.get("user_allows") or {}).items():
            if isinstance(perms, Iterable):
                self._user_allows[str(mid)] = {str(p).lower() for p in perms}

        for mid, perms in (data.get("user_denies") or {}).items():
            if isinstance(perms, Iterable):
                self._user_denies[str(mid)] = {str(p).lower() for p in perms}
