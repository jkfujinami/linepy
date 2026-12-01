# -*- coding: utf-8 -*-
"""
Protection module for LINE OC Bot.

保護モジュール:
    !protect (または !保護)       - 保護ステータス確認 (protection.status)
    !mute <@メンション|MID>       - ユーザーをミュート (protection.mute)
    !unmute <@メンション|MID>     - ミュート解除 (protection.unmute)
    !mutelist / !banlist         - ミュート一覧表示 (protection.list)

OpenChatSpace の MemberDirectory / PermissionPolicy / AuditLog を経由して動作し、
上位権限者の誤ミュートを防止する。
"""

import logging
import re
from typing import List, Optional

from line_bot.core.base import BaseModule
from line_bot.core.context import JoinContext, LeaveContext, MessageContext, RawEventContext
from line_bot.domain.ids import ScopeKind
from line_bot.domain.policy import Role
from line_bot.helpers.square_member import get_member_display_name

logger = logging.getLogger("line_bot.protection")

MID_PATTERN = re.compile(r"p[0-9a-f]{32}", re.IGNORECASE)


class ProtectionModule(BaseModule):
    """オープンチャット保護モジュール（OC独立コンテナ対応版）"""

    name = "protection"
    description = "オープンチャット保護モジュール（ミュート・荒らし保護）"
    priority = 85

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False

        cmd = ctx.command.lower()

        if cmd == "mute":
            if not ctx.require_permission("protection.mute"):
                return True
            return self._cmd_mute(ctx)

        if cmd == "unmute":
            if not ctx.require_permission("protection.unmute"):
                return True
            return self._cmd_unmute(ctx)

        if cmd in ("mutelist", "banlist"):
            if not ctx.require_permission("protection.list"):
                return True
            return self._cmd_mutelist(ctx)

        if cmd in ("protect", "保護"):
            return self._handle_protect(ctx)

        return False

    def _get_target_mids(self, ctx: MessageContext, args: Optional[List[str]] = None) -> List[str]:
        targets: List[str] = []
        if ctx.mentions:
            for m in ctx.mentions:
                mid = m.get("M") if isinstance(m, dict) else None
                if mid and mid not in targets:
                    targets.append(mid)

        text_to_search = " ".join(args) if args else ctx.command_args
        for mid in MID_PATTERN.findall(text_to_search):
            if mid not in targets:
                targets.append(mid)

        return targets

    def _cmd_mute(self, ctx: MessageContext, args: Optional[List[str]] = None) -> bool:
        target_mids = self._get_target_mids(ctx, args)
        if not target_mids:
            ctx.reply("⚠️ 対象をメンションまたはMIDで指定してください。\n例: !mute @メンバー または !mute p1234...")
            return True

        space = ctx.space
        if space is None:
            ctx.reply("⚠️ OCコンテナが解決できませんでした。")
            return True

        results = []
        for mid in target_mids:
            ok, reason = space.validate_role_change(
                actor_mid=ctx.sender_mid,
                target_mid=mid,
                new_role=Role.BANNED,
            )
            if not ok:
                results.append(f"❌ {mid[:12]}: {reason}")
                continue
            try:
                space.members.set_role(mid, Role.BANNED)
                space.audit.record(
                    actor_mid=ctx.sender_mid,
                    actor_name=ctx.sender_name or ctx.sender_mid[:12],
                    scope_kind=ScopeKind.OC.value,
                    scope_id=str(space.square_mid),
                    action="protection.mute",
                    detail=f"target={mid[:12]}",
                )
                name = get_member_display_name(self.client, mid)
                disp = f"{name} ({mid[:8]}...)" if name != "???" else mid[:12]
                results.append(f"✅ {disp}")
                logger.info("[Protection] User %s muted by %s in %s", mid, ctx.sender_mid, ctx.square_mid)
            except Exception as e:
                results.append(f"❌ {mid[:12]}: {e}")
                logger.error("[Protection] Failed to mute %s: %s", mid, e)

        ctx.reply("🔇 【ミュート設定】\n" + "\n".join(results))
        return True

    def _cmd_unmute(self, ctx: MessageContext, args: Optional[List[str]] = None) -> bool:
        target_mids = self._get_target_mids(ctx, args)
        if not target_mids:
            ctx.reply("⚠️ 対象をメンションまたはMIDで指定してください。\n例: !unmute @メンバー または !unmute p1234...")
            return True

        space = ctx.space
        if space is None:
            ctx.reply("⚠️ OCコンテナが解決できませんでした。")
            return True

        results = []
        for mid in target_mids:
            try:
                space.members.set_role(mid, Role.MEMBER)
                space.audit.record(
                    actor_mid=ctx.sender_mid,
                    actor_name=ctx.sender_name or ctx.sender_mid[:12],
                    scope_kind=ScopeKind.OC.value,
                    scope_id=str(space.square_mid),
                    action="protection.unmute",
                    detail=f"target={mid[:12]}",
                )
                name = get_member_display_name(self.client, mid)
                disp = f"{name} ({mid[:8]}...)" if name != "???" else mid[:12]
                results.append(f"✅ {disp}")
                logger.info("[Protection] User %s unmuted by %s in %s", mid, ctx.sender_mid, ctx.square_mid)
            except Exception as e:
                results.append(f"❌ {mid[:12]}: {e}")
                logger.error("[Protection] Failed to unmute %s: %s", mid, e)

        ctx.reply("🔊 【ミュート解除】\n" + "\n".join(results))
        return True

    def _cmd_mutelist(self, ctx: MessageContext) -> bool:
        space = ctx.space
        if space is None:
            return True

        banned_records = space.members.list_by_role(Role.BANNED)
        if not banned_records:
            ctx.reply("📋 現在ミュート中のユーザーはいません。")
            return True

        lines = [f"📋 【ミュート一覧】 (計 {len(banned_records)} 名)"]
        for rec in banned_records:
            name = rec.display_name or get_member_display_name(self.client, rec.mid)
            lines.append(f"・{name} (`{rec.mid}`)")

        ctx.reply("\n".join(lines))
        return True

    def _handle_protect(self, ctx: MessageContext) -> bool:
        args = ctx.command_args.strip().split()
        if not args:
            if not ctx.require_permission("protection.status"):
                return True
            return self._cmd_status(ctx)

        subcmd = args[0].lower()
        sub_args = args[1:]

        if subcmd in ("status", "ステータス"):
            if not ctx.require_permission("protection.status"):
                return True
            return self._cmd_status(ctx)

        if subcmd == "mute":
            if not ctx.require_permission("protection.mute"):
                return True
            return self._cmd_mute(ctx, sub_args)

        if subcmd == "unmute":
            if not ctx.require_permission("protection.unmute"):
                return True
            return self._cmd_unmute(ctx, sub_args)

        if subcmd in ("mutelist", "list", "banlist"):
            if not ctx.require_permission("protection.list"):
                return True
            return self._cmd_mutelist(ctx)

        if subcmd in ("help", "ヘルプ"):
            return self._cmd_help(ctx)

        ctx.reply(
            f"⚠️ 不明なサブコマンドです: {subcmd}\n"
            "使い方: !protect [status|mute|unmute|mutelist|help]"
        )
        return True

    def _cmd_status(self, ctx: MessageContext) -> bool:
        space = ctx.space
        scope = ctx.scope
        if space is None or scope is None:
            return True

        role = ctx.get_role()
        banned_count = len(space.members.list_by_role(Role.BANNED))
        ban_plan = space.guard.plan_ban_action(scope.settings)

        text = (
            f"🛡️ 【保護モジュール】\n"
            f"階層: {scope.scope_path}\n"
            f"実行者権限: {role.display_name}\n"
            f"現在ミュート中: {banned_count} 名\n"
            f"BAN時削除: {'ON' if ban_plan.delete_message else 'OFF'} / "
            f"キック: {'ON' if ban_plan.kick_user else 'OFF'}\n\n"
            f"コマンド:\n"
            f"!mute <@メンション|MID> - ミュート\n"
            f"!unmute <@メンション|MID> - 解除\n"
            f"!mutelist - 一覧表示\n"
            f"※ 処置設定は !cfg set ban.kick on 等で動的変更可能"
        )
        ctx.reply(text)
        return True

    def _cmd_help(self, ctx: MessageContext) -> bool:
        help_text = (
            "🛡️ 【保護コマンド一覧】\n"
            "!protect - 保護ステータス表示\n"
            "!mute <@メンション|MID> - ミュート登録 (protection.mute)\n"
            "!unmute <@メンション|MID> - ミュート解除 (protection.unmute)\n"
            "!mutelist - ミュート中一覧 (protection.list)\n"
            "※ `!protect mute ...` の形式でも実行可能です。"
        )
        ctx.reply(help_text)
        return True

    def on_join(self, ctx: JoinContext) -> None:
        pass

    def on_leave(self, ctx: LeaveContext) -> None:
        pass

    def on_raw_event(self, ctx: RawEventContext) -> None:
        pass
