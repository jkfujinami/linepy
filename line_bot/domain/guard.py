# -*- coding: utf-8 -*-
"""
Per-OpenChat Runtime Guard (Rate Limiter & BAN Enforcement Policy Evaluation).

各 OpenChatSpace が自身の RuntimeGuard を独立保有することで、
OCごとの設定 (rate.max_commands, rate.exempt_role 等) を即時反映し、
別OCへの状態干渉を完全に遮断する。
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional

from .policy import Role
from .settings import ScopedSettings


@dataclass(frozen=True)
class RateLimitDecision:
    """レート制限チェックの結果"""

    limited: bool
    newly_triggered: bool = False
    cooldown_seconds: int = 0
    should_warn: bool = False
    should_auto_mute: bool = False


@dataclass(frozen=True)
class BanActionPlan:
    """BANユーザー発言時の処置計画（該当スコープの設定から生成）"""

    log_only: bool
    delete_message: bool
    kick_user: bool
    warn_message: Optional[str]


class RuntimeGuard:
    """1つの OpenChatSpace 専用のランタイム保護エンジン"""

    def __init__(self) -> None:
        self._command_history: Dict[str, List[float]] = defaultdict(list)
        self._rate_limited_until: Dict[str, float] = {}

    def plan_ban_action(self, settings: ScopedSettings) -> BanActionPlan:
        return BanActionPlan(
            log_only=bool(settings.get("ban.log_only")),
            delete_message=bool(settings.get("ban.delete_message")),
            kick_user=bool(settings.get("ban.kick")),
            warn_message=settings.get("ban.warn_message"),
        )

    def check_rate_limit(
        self,
        *,
        member_mid: str,
        role: Role,
        is_global_admin: bool,
        settings: ScopedSettings,
        now: Optional[float] = None,
    ) -> RateLimitDecision:
        if not settings.get("rate.enabled"):
            return RateLimitDecision(limited=False)

        if is_global_admin:
            return RateLimitDecision(limited=False)

        exempt_role = Role.from_value(settings.get("rate.exempt_role"))
        if role >= exempt_role:
            return RateLimitDecision(limited=False)

        ts = time.time() if now is None else now

        # 1. 既にクールダウン中
        until = self._rate_limited_until.get(member_mid)
        if until is not None:
            if ts < until:
                return RateLimitDecision(
                    limited=True,
                    newly_triggered=False,
                    cooldown_seconds=max(1, int(until - ts)),
                )
            del self._rate_limited_until[member_mid]

        # 2. 時間枠内の履歴更新
        window = int(settings.get("rate.window_seconds"))
        max_cmds = int(settings.get("rate.max_commands"))
        cooldown = int(settings.get("rate.cooldown_seconds"))

        history = self._command_history[member_mid]
        history.append(ts)
        cutoff = ts - window
        history = [t for t in history if t > cutoff]
        self._command_history[member_mid] = history

        # 3. 超過判定
        if len(history) > max_cmds:
            self._rate_limited_until[member_mid] = ts + cooldown
            return RateLimitDecision(
                limited=True,
                newly_triggered=True,
                cooldown_seconds=cooldown,
                should_warn=bool(settings.get("rate.warn_user")),
                should_auto_mute=bool(settings.get("rate.auto_mute")),
            )

        return RateLimitDecision(limited=False)

    def clear_member(self, member_mid: str) -> None:
        self._command_history.pop(member_mid, None)
        self._rate_limited_until.pop(member_mid, None)
