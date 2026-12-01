# -*- coding: utf-8 -*-
"""
Test module for LINE OC Bot

!test コマンドで動作確認
"""

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.core.storage import Role


class TestModule(BaseModule):
    """
    テストモジュール

    Commands:
        !test - 動作確認と権限表示
        !myid - 自分のMIDを表示
        !stats - 自分の統計を表示
        !setrole <MID> <role> - 権限を設定（管理者のみ）

    ヘルプ表示は modules/help.py の HelpModule (!help) が一元管理する。
    """

    name = "test"
    description = "動作確認用テストモジュール"

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False
        if ctx.command == "test":
            if not ctx.require_permission("test.basic"):
                return True
            return self._cmd_test(ctx)
        elif ctx.command == "myid":
            if not ctx.require_permission("test.basic"):
                return True
            return self._cmd_myid(ctx)
        elif ctx.command == "stats":
            if not ctx.require_permission("test.basic"):
                return True
            return self._cmd_stats(ctx)
        elif ctx.command == "おっぱいみせて":
            if not ctx.require_permission("test.basic"):
                return True
            return self._cmd_oppai(ctx)
        elif ctx.command == "setrole":
            if not ctx.require_permission("oc.perm.role"):
                return True
            return self._cmd_setrole(ctx)

        return False

    def _cmd_test(self, ctx: MessageContext) -> bool:
        """!test - 動作確認"""
        role = ctx.get_role()

        text = (
            f"👋 Hello! Test!\n"
            f"\n"
            f"📌 あなたの情報:\n"
            f"・名前: {ctx.sender_name}\n"
            f"・権限: {role.display_name}\n"
            f"・MID: {ctx.sender_mid[:12]}...\n"
        )

        ctx.reply(text)
        return True

    def _cmd_oppai(self, ctx: MessageContext) -> bool:
        """!oppai - おっぱい見せて"""
        ctx.reply("""自分のみとけ😆""")
        return True

    def _cmd_myid(self, ctx: MessageContext) -> bool:
        """!myid - 自分のMIDを表示"""
        ctx.reply(f"🆔 あなたのMID:\n{ctx.sender_mid}")
        return True

    def _cmd_stats(self, ctx: MessageContext) -> bool:
        """!stats - 自分の統計を表示"""
        storage = self.bot.get_square_storage(ctx.square_mid)
        user = storage.get_user(ctx.sender_mid)
        role = Role.from_value(user.get("role", Role.MEMBER))

        text = (
            f"📊 あなたの統計:\n"
            f"\n"
            f"・権限: {role.display_name}\n"
            f"・発言数: {user.get('message_count', 0):,}\n"
            f"・最終発言: {user.get('last_seen', '不明')}\n"
            f"・参加日時: {user.get('joined_at', '不明')}\n"
        )

        ctx.reply(text)
        return True

    def _cmd_setrole(self, ctx: MessageContext) -> bool:
        """!setrole <MID> <role> - 権限を設定（管理者のみ）"""
        args = ctx.command_args.split()
        if len(args) < 2:
            ctx.reply("❌ 使い方: !setrole <MID> <role>\n役職: banned, guest, member, trusted, moderator, admin")
            return True

        target_mid = args[0]
        role_name = args[1].lower()

        new_role = Role.from_name(role_name)
        if new_role is None:
            ctx.reply(f"❌ 不正な役職: {role_name}")
            return True

        space = ctx.space
        if space is not None:
            ok, reason = space.validate_role_change(
                actor_mid=ctx.sender_mid,
                target_mid=target_mid,
                new_role=new_role,
            )
            if not ok:
                ctx.reply(f"❌ {reason}")
                return True
            space.members.set_role(target_mid, new_role)
            space.audit.record(
                actor_mid=ctx.sender_mid,
                actor_name=ctx.sender_name or ctx.sender_mid[:12],
                scope_kind="oc",
                scope_id=str(space.square_mid),
                action="perm.role",
                detail=f"target={target_mid[:12]} role={new_role.short_name}",
            )
        else:
            my_role = ctx.get_role()
            if new_role >= my_role and not ctx.is_global_admin():
                ctx.reply("❌ 自分以上の権限は設定できません")
                return True
            storage = self.bot.get_square_storage(ctx.square_mid)
            storage.set_role(target_mid, new_role)

        ctx.reply(f"✅ 権限を設定しました: {new_role.display_name}")
        return True
