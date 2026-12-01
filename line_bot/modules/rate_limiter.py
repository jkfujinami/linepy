# -*- coding: utf-8 -*-
"""
Rate Limiter module for LINE OC Bot.

各 OpenChatSpace が独立して保有する RuntimeGuard を使い、
OC / トークルーム / スレッドごとの設定 (rate.*) に従ってコマンド連投を制限する。
"""

import logging

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.domain.policy import Role

logger = logging.getLogger("line_bot.rate_limiter")


class RateLimiterModule(BaseModule):
    """OC独立のレート制限モジュール（階層設定連動版）"""

    name = "rate_limiter"
    description = "コマンドレート制限"
    priority = 99

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False

        space = ctx.space
        scope = ctx.scope
        if space is None or scope is None:
            return False

        decision = space.guard.check_rate_limit(
            member_mid=ctx.sender_mid,
            role=ctx.get_role(),
            is_global_admin=ctx.is_global_admin(),
            settings=scope.settings,
        )
        if not decision.limited:
            return False

        if not decision.newly_triggered:
            logger.debug("[RATE] User %s is rate-limited in %s", ctx.sender_mid[:12], space.square_mid.short)
            return True

        logger.warning(
            "[RATE] User %s exceeded rate limit in %s (cooldown=%ds)",
            ctx.sender_mid[:12],
            space.square_mid.short,
            decision.cooldown_seconds,
        )

        if decision.should_warn:
            ctx.reply(
                f"⚠️ コマンドの連続投稿を検知しました。{decision.cooldown_seconds}秒間コマンドを無視します。"
            )

        if decision.should_auto_mute:
            try:
                space.members.set_role(ctx.sender_mid, Role.BANNED)
                space.audit.record(
                    actor_mid="system:rate_limiter",
                    actor_name="RateLimiter",
                    scope_kind=scope.scope_kind.value,
                    scope_id=scope.scope_id,
                    action="auto_mute",
                    detail=f"target={ctx.sender_mid[:12]}",
                )
                ctx.reply("🔇 自動ミュートしました。")
            except Exception as e:
                logger.warning("[RATE] Failed to auto-mute: %s", e)

        return True
