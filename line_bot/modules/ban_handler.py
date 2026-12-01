# -*- coding: utf-8 -*-
"""
BAN Handler module for LINE OC Bot.

BAN(ミュート)ユーザーの発言を最優先で処理する (priority=100)。
処置内容 (delete_message / kick / warn_message / log_only) は
OC / Room / Thread ごとの設定コンテナから動的に解決される。
"""

import logging
from typing import Optional

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext

logger = logging.getLogger("line_bot.ban_handler")


class BanHandlerModule(BaseModule):
    """BANハンドラモジュール（階層設定連動版）"""

    name = "ban_handler"
    description = "BANユーザーの発言を処理"
    priority = 100

    # フォールバック既定値（ScopeNode が解決できないテスト環境向け）
    kick_banned: bool = False
    delete_message: bool = True
    warn_message: Optional[str] = None
    log_only: bool = False

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.is_banned():
            return False
        return self.on_banned_message(ctx)

    def on_banned_message(self, ctx: MessageContext) -> bool:
        logger.info(
            "[BAN] User %s (%s) sent message in %s",
            ctx.sender_name,
            ctx.sender_mid[:12],
            ctx.chat_mid[:12],
        )

        if ctx.space is not None and ctx.scope is not None:
            plan = ctx.space.guard.plan_ban_action(ctx.scope.settings)
            log_only = plan.log_only
            delete_message = plan.delete_message
            kick_banned = plan.kick_user
            warn_message = plan.warn_message
        else:
            log_only = self.log_only
            delete_message = self.delete_message
            kick_banned = self.kick_banned
            warn_message = self.warn_message

        if log_only:
            return True

        if warn_message:
            ctx.reply(warn_message)

        if delete_message:
            try:
                self.client.square.destroySquareMessage(
                    squareChatMid=ctx.chat_mid,
                    messageId=ctx.message_id,
                )
                logger.info("[BAN] Deleted message: %s", ctx.message_id)
            except Exception as e:
                logger.warning("[BAN] Failed to delete message: %s", e)

        if kick_banned:
            try:
                self.client.square.deleteOtherFromSquare(
                    ctx.square_mid, ctx.sender_mid
                )
                logger.info("[BAN] Kicked user: %s", ctx.sender_mid[:12])
            except Exception as e:
                logger.warning("[BAN] Failed to kick: %s", e)

        return True
