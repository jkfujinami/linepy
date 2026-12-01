# -*- coding: utf-8 -*-
"""
Hierarchical Typed Settings System for LINE OC Bot.

Global -> OpenChatSpace (OC) -> ChatRoom (トーク) -> ChatThread (スレッド)
の4階層で型安全に設定を継承・上書きする。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from .ids import ScopeKind
from .policy import Role


class SettingValidationError(ValueError):
    """設定値の型・範囲・スコープ制約違反"""


class SettingType(str, Enum):
    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    STR = "str"
    CHOICE = "choice"
    ROLE = "role"


@dataclass(frozen=True)
class SettingSpec:
    """1つの設定項目のスキーマ定義"""

    key: str
    value_type: SettingType
    default: Any
    description: str
    category: str
    nullable: bool = False
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    choices: Optional[Tuple[str, ...]] = None
    allowed_scopes: Tuple[ScopeKind, ...] = (
        ScopeKind.GLOBAL,
        ScopeKind.OC,
        ScopeKind.ROOM,
        ScopeKind.THREAD,
    )

    def parse(self, raw: Any) -> Any:
        """チャット入力文字列や生JSON値を検証して型変換する"""
        if raw is None:
            if self.nullable:
                return None
            raise SettingValidationError(f"{self.key} に null/none は指定できません")

        if isinstance(raw, str):
            trimmed = raw.strip()
            if self.nullable and trimmed.lower() in ("none", "null", "off", "clear", "なし") and self.value_type == SettingType.STR:
                return None

        if self.value_type == SettingType.BOOL:
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, (int, float)) and raw in (0, 1):
                return bool(raw)
            if isinstance(raw, str):
                low = raw.strip().lower()
                if low in ("true", "1", "on", "yes", "enable", "enabled", "有効"):
                    return True
                if low in ("false", "0", "off", "no", "disable", "disabled", "無効"):
                    return False
            raise SettingValidationError(
                f"{self.key} は on/off (true/false) で指定してください (入力: {raw!r})"
            )

        if self.value_type == SettingType.INT:
            if isinstance(raw, bool):
                raise SettingValidationError(f"{self.key} は整数で指定してください")
            try:
                val = int(str(raw).strip())
            except ValueError as exc:
                raise SettingValidationError(
                    f"{self.key} は整数で指定してください (入力: {raw!r})"
                ) from exc
            if self.min_value is not None and val < self.min_value:
                raise SettingValidationError(f"{self.key} は {int(self.min_value)} 以上にしてください")
            if self.max_value is not None and val > self.max_value:
                raise SettingValidationError(f"{self.key} は {int(self.max_value)} 以下にしてください")
            return val

        if self.value_type == SettingType.FLOAT:
            if isinstance(raw, bool):
                raise SettingValidationError(f"{self.key} は数値で指定してください")
            try:
                val = float(str(raw).strip())
            except ValueError as exc:
                raise SettingValidationError(
                    f"{self.key} は数値で指定してください (入力: {raw!r})"
                ) from exc
            if self.min_value is not None and val < self.min_value:
                raise SettingValidationError(f"{self.key} は {self.min_value} 以上にしてください")
            if self.max_value is not None and val > self.max_value:
                raise SettingValidationError(f"{self.key} は {self.max_value} 以下にしてください")
            return val

        if self.value_type == SettingType.CHOICE:
            val = str(raw).strip().lower()
            valid = self.choices or ()
            if val not in valid:
                raise SettingValidationError(
                    f"{self.key} は {' / '.join(valid)} のいずれかを指定してください (入力: {raw!r})"
                )
            return val

        if self.value_type == SettingType.ROLE:
            if isinstance(raw, Role):
                return int(raw)
            if isinstance(raw, int) and not isinstance(raw, bool):
                try:
                    return int(Role(raw))
                except ValueError as exc:
                    raise SettingValidationError(f"不正なロール値です: {raw}") from exc
            role = Role.from_name(str(raw))
            if role is None:
                raise SettingValidationError(
                    f"{self.key} はロール名 (guest/member/trusted/moderator/admin/owner) で指定してください"
                )
            return int(role)

        # STR
        val = str(raw)
        return val

    def format_value(self, value: Any) -> str:
        if value is None:
            return "(なし)"
        if self.value_type == SettingType.BOOL:
            return "ON" if value else "OFF"
        if self.value_type == SettingType.ROLE:
            return Role.from_value(value).short_name
        return str(value)

    def hint(self) -> str:
        if self.value_type == SettingType.BOOL:
            return "on | off"
        if self.value_type == SettingType.CHOICE and self.choices:
            return " | ".join(self.choices)
        if self.value_type == SettingType.ROLE:
            return "guest | member | trusted | moderator | admin | owner"
        if self.value_type in (SettingType.INT, SettingType.FLOAT):
            lo = "" if self.min_value is None else str(int(self.min_value))
            hi = "" if self.max_value is None else str(int(self.max_value))
            return f"{self.value_type.value} ({lo}..{hi})"
        return "text (noneで解除)" if self.nullable else "text"


class SettingRegistry:
    """全設定スキーマのレジストリ"""

    def __init__(self) -> None:
        self._specs: Dict[str, SettingSpec] = {}
        self._register_defaults()

    def register(self, spec: SettingSpec) -> None:
        self._specs[spec.key] = spec

    def register_feature(self, feature_name: str, description: str, default: bool = True) -> None:
        key = f"feature.{feature_name}"
        self.register(
            SettingSpec(
                key=key,
                value_type=SettingType.BOOL,
                default=default,
                description=f"機能ON/OFF: {description}",
                category="feature",
            )
        )

    def get(self, key: str) -> Optional[SettingSpec]:
        return self._specs.get(key)

    def all_specs(self, category: Optional[str] = None) -> List[SettingSpec]:
        specs = list(self._specs.values())
        if category:
            cat = category.strip().lower()
            specs = [s for s in specs if s.category == cat]
        return specs

    def categories(self) -> List[str]:
        seen: List[str] = []
        for spec in self._specs.values():
            if spec.category not in seen:
                seen.append(spec.category)
        return seen

    def feature_names(self) -> List[str]:
        prefix = "feature."
        return [k[len(prefix) :] for k in self._specs if k.startswith(prefix)]

    def _register_defaults(self) -> None:
        specs = [
            # --- BAN / 保護 ---
            SettingSpec("ban.delete_message", SettingType.BOOL, True, "BAN(ミュート)ユーザーの発言を削除", "ban"),
            SettingSpec("ban.kick", SettingType.BOOL, False, "BANユーザー発言時に自動キック", "ban"),
            SettingSpec("ban.warn_message", SettingType.STR, None, "BANユーザーへの警告文 (noneで無効)", "ban", nullable=True),
            SettingSpec("ban.log_only", SettingType.BOOL, False, "削除や警告をせずログ記録のみ行う", "ban"),
            # --- レート制限 ---
            SettingSpec("rate.enabled", SettingType.BOOL, True, "コマンド連投のレート制限を有効化", "rate"),
            SettingSpec("rate.max_commands", SettingType.INT, 3, "時間枠内の許容コマンド数", "rate", min_value=1, max_value=100),
            SettingSpec("rate.window_seconds", SettingType.INT, 10, "判定時間枠(秒)", "rate", min_value=1, max_value=3600),
            SettingSpec("rate.cooldown_seconds", SettingType.INT, 60, "超過時の制限時間(秒)", "rate", min_value=1, max_value=86400),
            SettingSpec("rate.auto_mute", SettingType.BOOL, False, "レート超過時に自動ミュート", "rate"),
            SettingSpec("rate.warn_user", SettingType.BOOL, True, "レート超過時に警告返信を送る", "rate"),
            SettingSpec("rate.exempt_role", SettingType.ROLE, int(Role.ADMIN), "レート制限を免除する最小ロール", "rate"),
            # --- ポリシー挙動 ---
            SettingSpec("policy.silent_on_deny", SettingType.BOOL, False, "権限不足時にエラー返信せず無視する", "policy"),
            # --- ルカAI ---
            SettingSpec("luka.mode", SettingType.CHOICE, "main", "ルカの応答先 (main / thread)", "luka", choices=("main", "thread")),
            SettingSpec("luka.auto_intervene", SettingType.BOOL, True, "ルカの自動介入(雑談への自発応答)", "luka"),
            SettingSpec(
                "luka.thread_mid",
                SettingType.STR,
                None,
                "ルカ専用スレッドMIDキャッシュ",
                "luka",
                nullable=True,
                allowed_scopes=(ScopeKind.ROOM,),
            ),
            # --- 入室応答 ---
            SettingSpec("join.welcome_enabled", SettingType.BOOL, False, "入室時の自動ウェルカムメッセージ", "join"),
            SettingSpec(
                "join.welcome_message",
                SettingType.STR,
                "ようこそ！!help でコマンド一覧を確認できます。",
                "join.welcome_enabled が ON の時の挨拶文",
                "join",
            ),
        ]
        for spec in specs:
            self.register(spec)

        # 機能トグル (OC / Room / Thread ごとに独立して ON/OFF 可能)
        features = [
            ("protection", "保護・ミュートコマンド (!mute/!unmute/!protect)"),
            ("luka", "AIキャラクター「ルカ」"),
            ("read_checker", "既読チェッカー (!rp)"),
            ("common", "汎用コマンド (!ping/!hello/!ticket/!thread)"),
            ("make", "名言カード画像生成 (!make)"),
            ("all_mention", "全体メンション (!all)"),
            ("role_sync", "LINE管理者/副官のロール同期 (!syncmod/!oc sync)"),
            ("join", "OC参加管理 (!join/!update/!pending)"),
            ("test", "テスト・本人情報 (!test/!myid/!stats)"),
        ]
        for name, desc in features:
            self.register_feature(name, desc, default=True)


DEFAULT_SETTING_REGISTRY = SettingRegistry()


@dataclass(frozen=True)
class ResolvedSetting:
    """階層解決された設定値と、その出所（どのスコープで定義されたか）"""

    key: str
    value: Any
    source_scope: ScopeKind
    source_id: str
    spec: SettingSpec


class ScopedSettings:
    """
    1つのスコープ階層 (Global / OC / Room / Thread) の設定コンテナ。

    自階層の上書き値だけを保持し、未設定キーは親スコープへ委譲する。
    """

    def __init__(
        self,
        *,
        scope_kind: ScopeKind,
        scope_id: str,
        parent: Optional["ScopedSettings"] = None,
        registry: SettingRegistry = DEFAULT_SETTING_REGISTRY,
        on_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.scope_kind = scope_kind
        self.scope_id = scope_id
        self.parent = parent
        self.registry = registry
        self._on_change = on_change
        self._overrides: Dict[str, Any] = {}

    def _notify(self) -> None:
        if self._on_change:
            self._on_change()

    def resolve(self, key: str) -> ResolvedSetting:
        spec = self.registry.get(key)
        if spec is None:
            raise SettingValidationError(f"不明な設定キーです: {key}")

        node: Optional[ScopedSettings] = self
        while node is not None:
            if key in node._overrides:
                return ResolvedSetting(
                    key=key,
                    value=node._overrides[key],
                    source_scope=node.scope_kind,
                    source_id=node.scope_id,
                    spec=spec,
                )
            node = node.parent

        return ResolvedSetting(
            key=key,
            value=spec.default,
            source_scope=ScopeKind.GLOBAL,
            source_id="default",
            spec=spec,
        )

    def get(self, key: str, default: Any = None) -> Any:
        if self.registry.get(key) is not None:
            return self.resolve(key).value
        # 未登録の任意レガシーキーへのフォールバック互換
        node: Optional[ScopedSettings] = self
        while node is not None:
            if key in node._overrides:
                return node._overrides[key]
            node = node.parent
        return default

    def set(self, key: str, raw_value: Any) -> Any:
        spec = self.registry.get(key)
        if spec is None:
            raise SettingValidationError(f"不明な設定キーです: {key}")
        if self.scope_kind not in spec.allowed_scopes:
            allowed = ", ".join(s.label for s in spec.allowed_scopes)
            raise SettingValidationError(
                f"{key} は {self.scope_kind.label} スコープでは設定できません (許可: {allowed})"
            )
        parsed = spec.parse(raw_value)
        self._overrides[key] = parsed
        self._notify()
        return parsed

    def set_raw(self, key: str, value: Any) -> None:
        """レガシー/内部用途の任意キー保存"""
        spec = self.registry.get(key)
        if spec is not None:
            value = spec.parse(value)
        self._overrides[key] = value
        self._notify()

    def unset(self, key: str) -> bool:
        if key in self._overrides:
            del self._overrides[key]
            self._notify()
            return True
        return False

    def clear_all(self) -> None:
        if self._overrides:
            self._overrides.clear()
            self._notify()

    def local_overrides(self) -> Dict[str, Any]:
        return dict(self._overrides)

    def is_empty(self) -> bool:
        return not self._overrides

    def all_resolved(self, category: Optional[str] = None) -> List[ResolvedSetting]:
        return [self.resolve(spec.key) for spec in self.registry.all_specs(category=category)]

    def to_dict(self) -> Dict[str, Any]:
        return dict(self._overrides)

    def load_dict(self, data: Dict[str, Any] | None) -> None:
        self._overrides.clear()
        if not isinstance(data, dict):
            return
        for key, value in data.items():
            spec = self.registry.get(key)
            if spec is not None:
                try:
                    self._overrides[key] = spec.parse(value)
                except SettingValidationError:
                    continue
            else:
                self._overrides[key] = value
