# -*- coding: utf-8 -*-
"""
Join replay module for LINE OC Bot.

入室時の自動返答を提供。
OC / トークルームごとの設定 (join.welcome_enabled, join.welcome_message) に連動する。
"""

import logging

from line_bot.core.base import BaseModule
from line_bot.core.context import JoinContext, MessageContext

logger = logging.getLogger("line_bot.join_replay")


class JoinReplayModule(BaseModule):
    """入室時ウェルカム応答モジュール（階層設定連動版）"""

    name = "join_replay"
    description = "入室時の自動返答"
    priority = 50

    def on_join(self, ctx: JoinContext) -> None:
        if not ctx.get_setting("join.welcome_enabled", False):
            return
        msg = ctx.get_setting("join.welcome_message")
        if not msg:
            return
        try:
            rendered = str(msg).replace("{name}", ctx.member_name or "メンバー")
            ctx.send_welcome(rendered)
        except Exception as e:
            logger.warning("[join_replay] Failed to send welcome message: %s", e)

    def on_message(self, ctx: MessageContext) -> bool:
        return False
