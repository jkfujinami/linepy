# -*- coding: utf-8 -*-
"""
Domain layer exports for LINE OC Bot.
"""

from .audit import AuditEntry, AuditLog
from .guard import BanActionPlan, RateLimitDecision, RuntimeGuard
from .ids import ChatMid, InvalidMidError, MemberMid, ScopeKind, ScopePath, SquareMid, ThreadMid
from .member import MemberDirectory, MemberRecord
from .openchat import ChatRoom, ChatThread, GlobalScope, OpenChatSpace, ScopeNode
from .policy import (
    DEFAULT_PERMISSION_CATALOG,
    AuthResult,
    PermissionCatalog,
    PermissionSpec,
    Role,
    ScopedPolicy,
    matches_permission,
)
from .settings import (
    DEFAULT_SETTING_REGISTRY,
    ResolvedSetting,
    ScopedSettings,
    SettingRegistry,
    SettingSpec,
    SettingType,
    SettingValidationError,
)

__all__ = [
    "ScopeKind",
    "ScopePath",
    "InvalidMidError",
    "SquareMid",
    "ChatMid",
    "ThreadMid",
    "MemberMid",
    "Role",
    "PermissionSpec",
    "PermissionCatalog",
    "DEFAULT_PERMISSION_CATALOG",
    "AuthResult",
    "ScopedPolicy",
    "matches_permission",
    "SettingType",
    "SettingSpec",
    "SettingRegistry",
    "DEFAULT_SETTING_REGISTRY",
    "SettingValidationError",
    "ResolvedSetting",
    "ScopedSettings",
    "MemberRecord",
    "MemberDirectory",
    "RateLimitDecision",
    "BanActionPlan",
    "RuntimeGuard",
    "AuditEntry",
    "AuditLog",
    "ScopeNode",
    "GlobalScope",
    "OpenChatSpace",
    "ChatRoom",
    "ChatThread",
]
