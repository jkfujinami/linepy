# -*- coding: utf-8 -*-
"""
Role Sync module for LINE OC Bot

LINE OpenChat側のネイティブな運営役職(管理者/副管理者)を検出し、
Bot内部のRole(core/storage.py)にMODERATOR以上として自動反映する。

Commands:
    !syncmod - このOCの管理者/副官にMODERATOR以上を自動付与 (権限不問)

権限チェックを設けていないのは意図的。このコマンドは実行者自身に何かを
付与するわけではなく、LINE側の権限情報(管理者/副管理者)という
Bot外部の権威あるデータソースをそのまま反映するだけなので、実行者が
誰であっても結果は変わらない(実行者本人が正規の管理者/副管理者で、かつ
Bot内部ではまだMODERATORに上がっていない、という"鶏と卵"状態を自力で
解消できるようにする狙いもある)。
"""

import logging
from typing import List

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.core.storage import Role

logger = logging.getLogger("line_bot.role_sync")

# LINE Square側のネイティブ役職 (linepy.models.generated.SquareMemberRole)
_SQUARE_ROLE_ADMIN = 1      # 管理者 (OCオーナー)
_SQUARE_ROLE_CO_ADMIN = 2   # 副管理者 ("副官")
_SQUARE_ROLE_LABELS = {
    _SQUARE_ROLE_ADMIN: "管理者",
    _SQUARE_ROLE_CO_ADMIN: "副官",
}

_MEMBERSHIP_STATE_JOINED = 2  # linepy.models.generated.SquareMembershipState.JOINED

_PAGE_LIMIT = 100
_MAX_SCANNED = 2000  # 暴走防止の安全上限(通常、管理者/副官はせいぜい数人〜数十人)


class RoleSyncModule(BaseModule):
    """
    OC運営役職からモデレーター権限を自動付与するモジュール

    Commands:
        !syncmod - このOCの管理者/副官にMODERATOR以上を自動付与 (権限不問)
    """

    name = "role_sync"
    description = "OC運営役職からモデレーター権限を自動付与"

    def on_message(self, ctx: MessageContext) -> bool:
        if ctx.command == "syncmod" or (
            ctx.command == "oc" and ctx.args and ctx.args[0].lower() == "sync"
        ):
            if not ctx.require_permission("oc.sync"):
                return True
            return self._cmd_syncmod(ctx)
        return False

    def _fetch_admins_and_co_admins(self, ctx: MessageContext) -> List:
        """このOCの管理者/副官(JOINED済み)を全件取得する(ページング)"""
        members = []
        continuation_token = ""
        while True:
            res = ctx.bot.client.square.searchSquareMembers(
                squareMid=ctx.square_mid,
                membershipState=_MEMBERSHIP_STATE_JOINED,
                includingMe=True,
                excludeBlockedMembers=True,
                continuationToken=continuation_token,
                limit=_PAGE_LIMIT,
                memberRoles=[_SQUARE_ROLE_ADMIN, _SQUARE_ROLE_CO_ADMIN],
            )
            members.extend(res.members)
            continuation_token = res.continuation_token
            if not continuation_token or len(members) >= _MAX_SCANNED:
                break
        return members

    def _cmd_syncmod(self, ctx: MessageContext) -> bool:
        """!syncmod - このOCの管理者/副官にMODERATOR以上を自動付与"""
        try:
            members = self._fetch_admins_and_co_admins(ctx)
        except Exception as e:
            ctx.reply(f"❌ メンバー取得に失敗しました: {e}")
            return True

        if not members:
            ctx.reply("📭 管理者/副官が見つかりませんでした")
            return True

        storage = self.bot.get_square_storage(ctx.square_mid)

        granted = []
        already_ok = []

        for member in members:
            mid = member.square_member_mid
            if not mid:
                continue

            square_role = int(member.role) if member.role is not None else None
            label = _SQUARE_ROLE_LABELS.get(square_role, "?")
            name = member.display_name or mid[:12]

            if member.display_name:
                storage.update_display_name(mid, member.display_name)

            if storage.get_role(mid) >= Role.MODERATOR:
                already_ok.append(f"{name}({label})")
                continue

            storage.set_role(mid, Role.MODERATOR)
            granted.append(f"{name}({label})")

        lines = [f"🔄 OC運営役職の同期結果 (対象{len(members)}人)"]
        if granted:
            lines.append(f"✅ MODERATOR付与: {len(granted)}人")
            lines.extend(f"  • {name}" for name in granted)
        if already_ok:
            lines.append(f"ℹ️ 既にMODERATOR以上: {len(already_ok)}人")

        ctx.reply("\n".join(lines))
        return True
