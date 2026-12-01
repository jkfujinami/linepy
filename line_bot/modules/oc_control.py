# -*- coding: utf-8 -*-
"""
OC Control Module (!oc / !perm / !cfg) for LINE OC Bot.

LINEチャット上から 4階層コンテナ
    Global -> OpenChatSpace (OC) -> ChatRoom (トーク・サブトーク) -> ChatThread (スレッド)
の権限と設定を動的に操作する。

加えて、Botオーナー (Global Admin) は任意のチャットから
全OC横断の一括書き換え (global / all) および他OC・他トーク・他スレッドの
リモート編集 (@<id> / target <id>) を実行できる。
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional, Tuple

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.domain.ids import ScopeKind
from line_bot.domain.openchat import OpenChatSpace, ScopeNode
from line_bot.domain.policy import Role
from line_bot.domain.settings import SettingValidationError

logger = logging.getLogger("line_bot.oc_control")

_MID_PATTERN = re.compile(r"[pu][0-9a-f]{32}", re.IGNORECASE)

_SCOPE_ALIASES = {
    "oc": ScopeKind.OC,
    "square": ScopeKind.OC,
    "room": ScopeKind.ROOM,
    "chat": ScopeKind.ROOM,
    "talk": ScopeKind.ROOM,
    "sub": ScopeKind.ROOM,
    "thread": ScopeKind.THREAD,
    "th": ScopeKind.THREAD,
    "global": ScopeKind.GLOBAL,
}


class OCControlModule(BaseModule):
    """OC独立コンテナの権限・設定をLINEチャットから動的操作するモジュール"""

    name = "oc_control"
    description = "OC/トーク/スレッド階層ごとの権限・設定の動的管理 (!oc / !perm / !cfg)"
    priority = 75

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False

        cmd = ctx.command.lower()
        if cmd == "oc":
            return self._handle_oc(ctx)
        if cmd in ("perm", "perms", "permission"):
            return self._handle_perm(ctx)
        if cmd in ("cfg", "config", "setting", "settings"):
            return self._handle_cfg(ctx)
        return False

    # =========================================================================
    # 共通ヘルパー
    # =========================================================================

    def _require_owner_cross_oc(self, ctx: MessageContext) -> bool:
        """全OC横断操作・リモートOC操作は Global Admin (Botオーナー) 限定"""
        if ctx.is_global_admin():
            return True
        if not ctx.get_setting("policy.silent_on_deny", False):
            ctx.reply("❌ 全OC横断・リモート操作はBotオーナー(グローバル管理者)のみ実行可能です。")
        return False

    def _known_square_mids(self, ctx: MessageContext) -> List[str]:
        mids = set(getattr(ctx.bot, "_chat_to_square", {}).values())
        if ctx.square_mid:
            mids.add(ctx.square_mid)
        return list(mids)

    def _is_remote_target_token(self, token: str) -> bool:
        """@s... / @m... / @t... のようなリモートスコープ指定トークンか判定"""
        if not token.startswith("@") or len(token) < 3:
            return False
        body = token[1:].lower()
        return body[0] in ("s", "m", "t") and re.fullmatch(r"[a-z0-9_-]+", body) is not None

    def _parse_remote_selector(
        self, ctx: MessageContext, args: List[str]
    ) -> Tuple[Optional[ScopeNode], List[str], Optional[str]]:
        """
        先頭が `@<id>` または `target <id>` / `to <id>` ならリモート ScopeNode を解決する。

        Returns:
            (remote_scope_or_None, remaining_args, error_msg_or_None)
        """
        if not args:
            return None, args, None

        first = args[0]
        target_id: Optional[str] = None
        rest: List[str] = args

        if self._is_remote_target_token(first):
            target_id = first[1:]
            rest = args[1:]
        elif first.lower() in ("target", "to") and len(args) >= 2:
            target_id = args[1].lstrip("@")
            rest = args[2:]

        if target_id is None:
            return None, args, None

        if not self._require_owner_cross_oc(ctx):
            return None, rest, "__DENIED__"

        node, err = ctx.bot.oc_repo.find_scope_by_id(
            target_id,
            extra_square_mids=self._known_square_mids(ctx),
            chat_to_square=getattr(ctx.bot, "_chat_to_square", None),
        )
        if err or node is None:
            return None, rest, err or f"対象が見つかりません: {target_id}"
        return node, rest, None

    def _resolve_target_scope(
        self, ctx: MessageContext, kind: ScopeKind
    ) -> Tuple[Optional[ScopeNode], Optional[str]]:
        """指定された ScopeKind に対応する実 ScopeNode を返す"""
        if kind == ScopeKind.GLOBAL:
            if not ctx.is_global_admin():
                return None, "global スコープの変更はBotオーナー(グローバル管理者)のみ実行できます。"
            return ctx.bot.global_scope, None

        if ctx.space is None:
            return None, "このチャットに対応するOCコンテナを解決できませんでした。"

        if kind == ScopeKind.OC:
            return ctx.space, None

        if kind == ScopeKind.ROOM:
            if ctx.room is None:
                return None, "現在のトークルームを解決できませんでした。"
            return ctx.room, None

        if kind == ScopeKind.THREAD:
            if ctx.thread is None:
                return (
                    None,
                    "thread スコープの操作は対象スレッド内から実行してください。",
                )
            return ctx.thread, None

        return None, f"未対応のスコープです: {kind}"

    def _extract_target_mids(self, ctx: MessageContext, tokens: List[str]) -> List[str]:
        targets: List[str] = []
        if ctx.mentions:
            for item in ctx.mentions:
                mid = item.get("M") if isinstance(item, dict) else None
                if mid and mid not in targets:
                    targets.append(mid)
        for token in tokens:
            for mid in _MID_PATTERN.findall(token):
                if mid not in targets:
                    targets.append(mid)
        return targets

    def _strip_target_tokens(self, tokens: List[str]) -> List[str]:
        cleaned: List[str] = []
        for tok in tokens:
            if tok.startswith("@") or _MID_PATTERN.fullmatch(tok):
                continue
            cleaned.append(tok)
        return cleaned

    def _display_member(self, space: Optional[OpenChatSpace], member_mid: str) -> str:
        if space is not None:
            rec = space.members.get(member_mid)
            if rec and rec.display_name:
                return f"{rec.display_name} ({member_mid[:8]}...)"
        return f"{member_mid[:12]}..."

    def _record_audit(
        self,
        ctx: MessageContext,
        target_scope: ScopeNode,
        action: str,
        detail: str,
    ) -> None:
        owner_space = target_scope.space or ctx.space
        if owner_space is None:
            return
        owner_space.audit.record(
            actor_mid=ctx.sender_mid,
            actor_name=ctx.sender_name or ctx.sender_mid[:12],
            scope_kind=target_scope.scope_kind.value,
            scope_id=target_scope.scope_id,
            action=action,
            detail=detail,
        )

    # =========================================================================
    # !oc コマンド群
    # =========================================================================

    def _handle_oc(self, ctx: MessageContext) -> bool:
        args = ctx.args

        # 全OC横断操作: !oc list / !oc all preset <name>
        if args and args[0].lower() == "list":
            if not self._require_owner_cross_oc(ctx):
                return True
            return self._oc_list(ctx)

        if args and args[0].lower() == "all":
            if not self._require_owner_cross_oc(ctx):
                return True
            return self._oc_all(ctx, args[1:])

        # リモートOC指定: !oc @s03bc8 [status|tree|preset|audit] / !oc target s03bc8 ...
        remote_node, rest, err = self._parse_remote_selector(ctx, args)
        if err == "__DENIED__":
            return True
        if err:
            ctx.reply(f"⚠️ {err}")
            return True

        target_space: Optional[OpenChatSpace] = ctx.space
        target_scope: Optional[ScopeNode] = ctx.scope
        if remote_node is not None:
            target_scope = remote_node
            target_space = remote_node.space
            if target_space is None:
                ctx.reply("⚠️ OC単位のID (s...) またはトーク/スレッドIDを指定してください。")
                return True
            args = rest

        sub = args[0].lower() if args else "status"

        if sub in ("status", "info"):
            if remote_node is None and not ctx.require_permission("oc.status"):
                return True
            return self._oc_status(ctx, target_space, target_scope)

        if sub == "tree":
            if remote_node is None and not ctx.require_permission("oc.status"):
                return True
            return self._oc_tree(ctx, target_space)

        if sub == "preset":
            if remote_node is None and not ctx.require_permission("oc.cfg.manage"):
                return True
            return self._oc_preset(ctx, target_space, args[1:])

        if sub == "audit":
            if remote_node is None and not ctx.require_permission("oc.audit"):
                return True
            return self._oc_audit(ctx, target_space, args[1:])

        if sub == "sync":
            return False

        if sub in ("help", "?"):
            ctx.reply(
                "【OCコンテナ管理 (!oc)】\n"
                "!oc status - このOCと現在トーク/スレッドの概要\n"
                "!oc tree - OC > トーク > スレッドの入れ子設定一覧\n"
                "!oc sync - LINE管理者/副官をこのOCのMODERATORへ同期\n"
                "!oc preset <strict|normal|relaxed> - 運用プリセット一括適用\n"
                "!oc audit [件数] - 権限・設定変更の監査ログ\n"
                "\n"
                "【オーナー専用・全OC横断】\n"
                "!oc list - 管理中の全OC一覧 (短縮ID表示)\n"
                "!oc all preset <strict|normal|relaxed> - 全OCへプリセット一括適用\n"
                "!oc target <ID> [status|tree|preset|audit] - 別OCをリモート操作 (@ID も可)"
            )
            return True

        ctx.reply(
            f"⚠️ 不明なサブコマンドです: {sub}\n"
            "使い方: !oc [status|tree|sync|preset|audit|list|all|target|help]"
        )
        return True

    def _oc_list(self, ctx: MessageContext) -> bool:
        spaces = ctx.bot.oc_repo.get_all_spaces(extra_square_mids=self._known_square_mids(ctx))
        if not spaces:
            ctx.reply("📋 管理対象のOCはまだありません。")
            return True

        lines = [f"【管理中OC一覧 ({len(spaces)}件)】"]
        for i, sp in enumerate(spaces[:40], start=1):
            cur = " ★現在" if str(sp.square_mid) == ctx.square_mid else ""
            label = sp.name or "(名称未取得)"
            cfg_n = len(sp.settings.local_overrides())
            pol_n = len(sp.policy.to_dict())
            room_n = len(sp.list_rooms())
            lines.append(
                f"{i}. {sp.square_mid.short} {label}{cur}\n"
                f"   メンバー:{sp.members.count()} / トーク:{room_n} / cfg:{cfg_n} / perm:{pol_n}"
            )
        if len(spaces) > 40:
            lines.append(f"...他 {len(spaces) - 40}件")
        lines.append("\nリモート操作例: !cfg target <先頭ID> set ban.kick on")
        ctx.reply("\n".join(lines))
        return True

    def _oc_all(self, ctx: MessageContext, args: List[str]) -> bool:
        if len(args) >= 2 and args[0].lower() == "preset":
            try:
                label, count = ctx.bot.oc_repo.apply_preset_to_all(
                    args[1],
                    actor_mid=ctx.sender_mid,
                    actor_name=ctx.sender_name or ctx.sender_mid[:12],
                    extra_square_mids=self._known_square_mids(ctx),
                )
                ctx.reply(f"✅ 全OC ({count}件) へプリセットを一括適用しました: {label}")
            except ValueError as exc:
                ctx.reply(f"⚠️ {exc}")
            return True

        ctx.reply("使い方: !oc all preset <strict|normal|relaxed>")
        return True

    def _oc_status(
        self,
        ctx: MessageContext,
        space: Optional[OpenChatSpace],
        scope: Optional[ScopeNode],
    ) -> bool:
        if space is None or scope is None:
            ctx.reply("⚠️ OCコンテナが解決できませんでした。")
            return True

        banned_cnt = len(space.members.list_by_role(Role.BANNED))
        mod_cnt = len(space.members.list_min_role(Role.MODERATOR))
        rooms = space.list_rooms()
        thread_cnt = sum(len(r.list_threads()) for r in rooms)

        disabled_features = [
            f
            for f in scope.settings.registry.feature_names()
            if not scope.get_setting(f"feature.{f}", True)
        ]
        disabled_str = ", ".join(disabled_features) if disabled_features else "なし"

        rate_str = (
            f"ON ({scope.get_setting('rate.max_commands')}回/{scope.get_setting('rate.window_seconds')}秒, "
            f"免除={Role.from_value(scope.get_setting('rate.exempt_role')).short_name})"
            if scope.get_setting("rate.enabled")
            else "OFF"
        )
        ban_str = (
            f"削除={'ON' if scope.get_setting('ban.delete_message') else 'OFF'} / "
            f"キック={'ON' if scope.get_setting('ban.kick') else 'OFF'}"
        )

        lines = [
            "【OCコンテナ ステータス】",
            f"階層: {scope.scope_path}",
            f"メンバー台帳: {space.members.count()}名 (運営系: {mod_cnt}名 / ミュート: {banned_cnt}名)",
            f"管理中トーク: {len(rooms)}部屋 / スレッド: {thread_cnt}件",
            f"BAN処置: {ban_str}",
            f"レート制限: {rate_str}",
            f"ルカ: mode={scope.get_setting('luka.mode')} / 自動介入={'ON' if scope.get_setting('luka.auto_intervene') else 'OFF'}",
            f"無効化中の機能: {disabled_str}",
            "詳細: !oc tree / !cfg / !perm show",
        ]
        ctx.reply("\n".join(lines))
        return True

    def _oc_tree(self, ctx: MessageContext, space: Optional[OpenChatSpace]) -> bool:
        if space is None:
            ctx.reply("⚠️ OCコンテナが解決できませんでした。")
            return True

        oc_label = space.name or space.square_mid.short
        oc_cfg_n = len(space.settings.local_overrides())
        oc_pol_n = len(space.policy.to_dict())
        lines = [
            "【OC 入れ子構造ツリー】",
            f"OC: {oc_label} ({space.square_mid.short}) [cfg:{oc_cfg_n}, perm:{oc_pol_n}]",
        ]

        rooms = space.list_rooms()
        if not rooms:
            lines.append("  (サブトーク / トーク設定なし)")
        else:
            for r_idx, room in enumerate(rooms):
                is_last_room = r_idx == len(rooms) - 1
                branch = "└" if is_last_room else "├"
                cur_mark = " ★現在地" if str(room.chat_mid) == ctx.chat_mid and not ctx.thread_mid else ""
                r_label = room.name or room.chat_mid.short
                r_cfg_n = len(room.settings.local_overrides())
                r_pol_n = len(room.policy.to_dict())
                lines.append(
                    f"  {branch} Room: {r_label} ({room.chat_mid.short}) [cfg:{r_cfg_n}, perm:{r_pol_n}]{cur_mark}"
                )

                threads = room.list_threads()
                indent = "    " if is_last_room else "  │ "
                for t_idx, thread in enumerate(threads):
                    t_branch = "└" if t_idx == len(threads) - 1 else "├"
                    t_cur = " ★現在地" if str(thread.thread_mid) == (ctx.thread_mid or "") else ""
                    t_label = thread.name or thread.thread_mid.short
                    t_cfg_n = len(thread.settings.local_overrides())
                    t_pol_n = len(thread.policy.to_dict())
                    lines.append(
                        f"{indent}{t_branch} Thread: {t_label} ({thread.thread_mid.short}) [cfg:{t_cfg_n}, perm:{t_pol_n}]{t_cur}"
                    )

        ctx.reply("\n".join(lines))
        return True

    def _oc_preset(
        self, ctx: MessageContext, space: Optional[OpenChatSpace], args: List[str]
    ) -> bool:
        if not args or space is None:
            ctx.reply("使い方: !oc preset <strict|normal|relaxed>")
            return True
        try:
            label = space.apply_preset(
                args[0],
                actor_mid=ctx.sender_mid,
                actor_name=ctx.sender_name or ctx.sender_mid[:12],
            )
            ctx.reply(f"✅ [{space.square_mid.short}] プリセットを適用しました: {label}")
        except ValueError as exc:
            ctx.reply(f"⚠️ {exc}")
        return True

    def _oc_audit(
        self, ctx: MessageContext, space: Optional[OpenChatSpace], args: List[str]
    ) -> bool:
        if space is None:
            return True
        limit = 10
        if args and args[0].isdigit():
            limit = max(1, min(30, int(args[0])))
        entries = space.audit.recent(limit=limit)
        if not entries:
            ctx.reply(f"📋 [{space.square_mid.short}] 監査ログはまだありません。")
            return True
        lines = [f"📋 監査ログ [{space.square_mid.short}] (直近 {len(entries)}件)"]
        for e in entries:
            lines.append(f"・[{e.timestamp}] ({e.scope_kind}) {e.actor_name}: {e.action} {e.detail}")
        ctx.reply("\n".join(lines))
        return True

    # =========================================================================
    # !perm コマンド群
    # =========================================================================

    def _handle_perm(self, ctx: MessageContext) -> bool:
        args = ctx.args
        if not args:
            if not ctx.require_permission("oc.perm.view"):
                return True
            return self._perm_show(ctx, ctx.scope, [])

        # 1. 全OC横断一括操作: !perm all <grant|revoke|reset> ...
        if args[0].lower() == "all":
            if not self._require_owner_cross_oc(ctx):
                return True
            return self._perm_all(ctx, args[1:])

        # 2. リモートスコープ指定: !perm @<id> ... / !perm target <id> ...
        remote_node, rest, err = self._parse_remote_selector(ctx, args)
        if err == "__DENIED__":
            return True
        if err:
            ctx.reply(f"⚠️ {err}")
            return True

        is_remote = remote_node is not None
        if is_remote:
            args = rest
            if not args:
                return self._perm_keys(ctx, remote_node)

        # 3. 通常スコープ指定: [oc|room|thread|global]
        scope_kind = ScopeKind.OC
        idx = 0
        if not is_remote and args[0].lower() in _SCOPE_ALIASES and len(args) >= 2:
            scope_kind = _SCOPE_ALIASES[args[0].lower()]
            idx = 1

        sub = args[idx].lower()
        sub_rest = args[idx + 1 :]

        def _get_scope() -> Tuple[Optional[ScopeNode], Optional[str]]:
            if is_remote:
                return remote_node, None
            return self._resolve_target_scope(ctx, scope_kind)

        if sub in ("show", "info", "me"):
            if not is_remote and not ctx.require_permission("oc.perm.view"):
                return True
            target = remote_node if is_remote else ctx.scope
            return self._perm_show(ctx, target, sub_rest)

        if sub in ("keys", "list"):
            if not is_remote and not ctx.require_permission("oc.perm.view"):
                return True
            target = remote_node if is_remote else ctx.scope
            return self._perm_keys(ctx, target)

        if sub == "role":
            if not is_remote and not ctx.require_permission("oc.perm.role"):
                return True
            target_scope, serr = _get_scope()
            if serr or target_scope is None:
                ctx.reply(f"⚠️ {serr}")
                return True
            return self._perm_role(ctx, target_scope.space, sub_rest)

        if sub in ("allow", "deny"):
            if not is_remote and not ctx.require_permission("oc.perm.manage"):
                return True
            target_scope, serr = _get_scope()
            if serr or target_scope is None:
                ctx.reply(f"⚠️ {serr}")
                return True
            return self._perm_user_override(ctx, target_scope, sub, sub_rest)

        if sub == "clear":
            if not is_remote and not ctx.require_permission("oc.perm.manage"):
                return True
            target_scope, serr = _get_scope()
            if serr or target_scope is None:
                ctx.reply(f"⚠️ {serr}")
                return True
            return self._perm_user_clear(ctx, target_scope, sub_rest)

        if sub in ("grant", "revoke"):
            if not is_remote and not ctx.require_permission("oc.perm.manage"):
                return True
            target_scope, serr = _get_scope()
            if serr or target_scope is None:
                ctx.reply(f"⚠️ {serr}")
                return True
            return self._perm_role_override(ctx, target_scope, sub, sub_rest)

        if sub == "reset":
            if not is_remote and not ctx.require_permission("oc.perm.manage"):
                return True
            target_scope, serr = _get_scope()
            if serr or target_scope is None:
                ctx.reply(f"⚠️ {serr}")
                return True
            return self._perm_reset(ctx, target_scope)

        if sub in ("help", "?"):
            ctx.reply(
                "【権限管理 (!perm)】\n"
                "!perm show [@メンション] - 実効権限と上書き確認\n"
                "!perm keys - 権限キー一覧と現在スコープのロール差分\n"
                "!perm role @メンション <role> - 基本ロール変更\n"
                "!perm [oc|room|thread] allow/deny @メンション <key> - 個別許可/拒否\n"
                "!perm [oc|room|thread] clear @メンション [key] - 個別上書き解除\n"
                "!perm [oc|room|thread|global] grant/revoke <role> <key> - ロール権限束編集\n"
                "!perm [oc|room|thread|global] reset - ロール差分を初期化\n"
                "\n"
                "【オーナー専用・全OC横断】\n"
                "!perm all grant/revoke <role> <key> - 全OC横断でロール権限を強制統一\n"
                "!perm all reset - 全OCのロール権限差分を一括初期化\n"
                "!perm target <ID> <サブコマンド...> - 別OC/トーク/スレッドをリモート編集 (@ID も可)"
            )
            return True

        ctx.reply(f"⚠️ 不明なサブコマンドです: {sub}\n使い方: !perm help")
        return True

    def _perm_all(self, ctx: MessageContext, args: List[str]) -> bool:
        if not args:
            ctx.reply("使い方: !perm all <grant|revoke> <role> <key> / !perm all reset")
            return True

        action = args[0].lower()
        if action == "reset":
            res = ctx.bot.oc_repo.reset_role_policy_for_all(
                actor_mid=ctx.sender_mid,
                actor_name=ctx.sender_name or ctx.sender_mid[:12],
                extra_square_mids=self._known_square_mids(ctx),
            )
            ctx.reply(
                f"🔄 全OC横断でロール権限を初期化しました (対象OC: {res.total_ocs}件 / "
                f"解除: OC {res.affected_ocs} / トーク {res.affected_rooms} / スレッド {res.affected_threads})"
            )
            return True

        if action in ("grant", "revoke") and len(args) >= 3:
            role = Role.from_name(args[1])
            if role is None:
                ctx.reply(f"❌ 不正なロール名です: {args[1]}")
                return True
            pattern = args[2].lower()
            try:
                res = ctx.bot.oc_repo.apply_role_policy_to_all(
                    role,
                    pattern,
                    is_grant=(action == "grant"),
                    actor_mid=ctx.sender_mid,
                    actor_name=ctx.sender_name or ctx.sender_mid[:12],
                    extra_square_mids=self._known_square_mids(ctx),
                )
            except ValueError as exc:
                ctx.reply(f"❌ {exc}")
                return True

            verb = "付与" if action == "grant" else "剥奪"
            ctx.reply(
                f"✅ 全OC横断でロール {role.short_name} に {pattern} を強制{verb}しました。\n"
                f"対象OC: {res.total_ocs}件 (競合解除: OC {res.affected_ocs} / トーク {res.affected_rooms} / スレッド {res.affected_threads})"
            )
            return True

        ctx.reply("使い方: !perm all <grant|revoke> <role> <key> / !perm all reset")
        return True

    def _perm_show(
        self, ctx: MessageContext, scope: Optional[ScopeNode], rest: List[str]
    ) -> bool:
        if scope is None:
            return True
        space = scope.space

        targets = self._extract_target_mids(ctx, rest)
        target_mid = targets[0] if targets else ctx.sender_mid
        role = scope.get_member_role(target_mid)
        is_ga = scope.global_scope.is_global_admin(target_mid)
        eff = sorted(scope.effective_permissions(target_mid))
        overrides = scope.policy.get_user_overrides_chain(target_mid)

        lines = [
            f"【権限詳細: {self._display_member(space, target_mid)}】",
            f"評価スコープ: {scope.scope_path}",
            f"基本ロール: {role.display_name}" + (" (Global Owner)" if is_ga else ""),
        ]
        if overrides:
            lines.append("個別オーバーライド:")
            for skind, allows, denies in overrides:
                parts = []
                if allows:
                    parts.append(f"+allow({', '.join(sorted(allows))})")
                if denies:
                    parts.append(f"-deny({', '.join(sorted(denies))})")
                lines.append(f"  [{skind.label}] {' / '.join(parts)}")
        else:
            lines.append("個別オーバーライド: なし")

        lines.append(f"実効権限 ({len(eff)}件): {', '.join(eff) if eff else '(なし)'}")
        ctx.reply("\n".join(lines))
        return True

    def _perm_keys(self, ctx: MessageContext, scope: Optional[ScopeNode]) -> bool:
        if scope is None:
            return True
        lines = [f"【権限キー一覧】 (評価位置: {scope.scope_path})"]
        for spec in scope.policy.catalog.all_specs():
            lines.append(f"・{spec.key} [{spec.default_min_role.short_name}] - {spec.description}")

        deltas = scope.policy.role_delta_summary()
        if deltas:
            lines.append("\nこの階層のロール差分:")
            for r, (grants, revokes) in deltas.items():
                parts = []
                if grants:
                    parts.append(f"+{', '.join(sorted(grants))}")
                if revokes:
                    parts.append(f"-{', '.join(sorted(revokes))}")
                lines.append(f"  {r.short_name}: {' / '.join(parts)}")
        ctx.reply("\n".join(lines))
        return True

    def _perm_role(
        self, ctx: MessageContext, space: Optional[OpenChatSpace], rest: List[str]
    ) -> bool:
        if space is None:
            ctx.reply("⚠️ ロール変更の対象OCを解決できませんでした。")
            return True
        targets = self._extract_target_mids(ctx, rest)
        plain = self._strip_target_tokens(rest)
        if not targets or not plain:
            ctx.reply("⚠️ 使い方: !perm role <@メンション|MID> <banned|guest|member|trusted|moderator|admin>")
            return True

        role_name = plain[-1]
        new_role = Role.from_name(role_name)
        if new_role is None:
            ctx.reply(f"❌ 不正なロール名です: {role_name}")
            return True

        updated = []
        rejected = []
        for mid in targets:
            ok, err = space.validate_role_change(
                actor_mid=ctx.sender_mid,
                target_mid=mid,
                new_role=new_role,
            )
            if not ok:
                rejected.append(f"{self._display_member(space, mid)}: {err}")
                continue
            space.members.set_role(mid, new_role)
            self._record_audit(ctx, space, "perm.role", f"target={mid[:12]} role={new_role.short_name}")
            updated.append(self._display_member(space, mid))

        lines = []
        if updated:
            lines.append(f"✅ [{space.square_mid.short}] ロールを {new_role.display_name} へ更新しました:")
            lines.extend(f"・{u}" for u in updated)
        if rejected:
            lines.append("❌ 変更拒否:")
            lines.extend(f"・{r}" for r in rejected)
        ctx.reply("\n".join(lines))
        return True

    def _perm_user_override(
        self,
        ctx: MessageContext,
        target_scope: ScopeNode,
        action: str,
        rest: List[str],
    ) -> bool:
        targets = self._extract_target_mids(ctx, rest)
        plain = self._strip_target_tokens(rest)
        if not targets or not plain:
            ctx.reply(f"⚠️ 使い方: !perm [{target_scope.scope_kind.value}] {action} <@メンション|MID> <perm_key>")
            return True

        pattern = plain[-1].lower()
        is_allow = action == "allow"
        applied = []
        rejected = []

        for mid in targets:
            ok, reason = target_scope.validate_permission_mutation(
                actor_mid=ctx.sender_mid,
                perm_pattern=pattern,
                target_mid=mid,
                is_grant_or_allow=is_allow,
            )
            if not ok:
                rejected.append(f"{self._display_member(target_scope.space, mid)}: {reason}")
                continue
            if is_allow:
                target_scope.policy.allow_user(mid, pattern)
            else:
                target_scope.policy.deny_user(mid, pattern)
            self._record_audit(ctx, target_scope, f"perm.{action}", f"target={mid[:12]} key={pattern}")
            applied.append(self._display_member(target_scope.space, mid))

        lines = []
        if applied:
            verb = "個別許可" if is_allow else "個別拒否"
            lines.append(f"✅ [{target_scope.scope_path}] {verb}を設定: {pattern}")
            lines.extend(f"・{u}" for u in applied)
        if rejected:
            lines.append("❌ 設定拒否:")
            lines.extend(f"・{r}" for r in rejected)
        ctx.reply("\n".join(lines))
        return True

    def _perm_user_clear(
        self, ctx: MessageContext, target_scope: ScopeNode, rest: List[str]
    ) -> bool:
        targets = self._extract_target_mids(ctx, rest)
        plain = self._strip_target_tokens(rest)
        if not targets:
            ctx.reply(f"⚠️ 使い方: !perm [{target_scope.scope_kind.value}] clear <@メンション|MID> [perm_key]")
            return True

        pattern = plain[-1].lower() if plain else None
        cleared = []
        for mid in targets:
            if target_scope.policy.clear_user(mid, pattern):
                self._record_audit(
                    ctx,
                    target_scope,
                    "perm.clear",
                    f"target={mid[:12]} key={pattern or '*'}",
                )
                cleared.append(self._display_member(target_scope.space, mid))

        if not cleared:
            ctx.reply(f"ℹ️ [{target_scope.scope_path}] 解除対象の個別上書きはありませんでした。")
            return True
        ctx.reply(
            f"✅ [{target_scope.scope_path}] 個別上書きを解除しました ({pattern or '全件'}):\n"
            + "\n".join(f"・{u}" for u in cleared)
        )
        return True

    def _perm_role_override(
        self,
        ctx: MessageContext,
        target_scope: ScopeNode,
        action: str,
        rest: List[str],
    ) -> bool:
        if len(rest) < 2:
            ctx.reply(f"⚠️ 使い方: !perm [{target_scope.scope_kind.value}] {action} <role> <perm_key>")
            return True

        role = Role.from_name(rest[0])
        if role is None:
            ctx.reply(f"❌ 不正なロール名です: {rest[0]}")
            return True
        pattern = rest[1].lower()
        is_grant = action == "grant"

        ok, reason = target_scope.validate_permission_mutation(
            actor_mid=ctx.sender_mid,
            perm_pattern=pattern,
            target_role=role,
            is_grant_or_allow=is_grant,
        )
        if not ok:
            ctx.reply(f"❌ {reason}")
            return True

        if is_grant:
            target_scope.policy.grant_role(role, pattern)
        else:
            target_scope.policy.revoke_role(role, pattern)

        self._record_audit(ctx, target_scope, f"perm.{action}", f"role={role.short_name} key={pattern}")
        verb = "付与" if is_grant else "剥奪"
        ctx.reply(f"✅ [{target_scope.scope_path}] ロール {role.short_name} に {pattern} を{verb}しました。")
        return True

    def _perm_reset(self, ctx: MessageContext, target_scope: ScopeNode) -> bool:
        target_scope.policy.reset_roles()
        self._record_audit(ctx, target_scope, "perm.reset", "roles reset")
        ctx.reply(f"🔄 [{target_scope.scope_path}] ロール権限カスタマイズを初期化しました。")
        return True

    # =========================================================================
    # !cfg コマンド群
    # =========================================================================

    def _handle_cfg(self, ctx: MessageContext) -> bool:
        args = ctx.args
        if not args:
            if not ctx.require_permission("oc.cfg.view"):
                return True
            return self._cfg_list(ctx, ctx.scope, None)

        first = args[0].lower()

        # 1. 全OC横断の強制書き換え: !cfg all ...
        if first == "all":
            if not self._require_owner_cross_oc(ctx):
                return True
            return self._cfg_all(ctx, args[1:])

        # 2. リモートスコープ指定: !cfg @<id> ... / !cfg target <id> ...
        remote_node, rest, err = self._parse_remote_selector(ctx, args)
        if err == "__DENIED__":
            return True
        if err:
            ctx.reply(f"⚠️ {err}")
            return True

        is_remote = remote_node is not None
        if is_remote:
            if not rest:
                return self._cfg_list(ctx, remote_node, None)
            return self._cfg_dispatch_on_scope(ctx, remote_node, rest, is_remote=True)

        # 3. 通常の参照コマンド
        if first in ("list", "show"):
            if not ctx.require_permission("oc.cfg.view"):
                return True
            cat = args[1].lower() if len(args) > 1 else None
            return self._cfg_list(ctx, ctx.scope, cat)

        if first in ("keys", "help", "?"):
            if not ctx.require_permission("oc.cfg.view"):
                return True
            cat = args[1].lower() if len(args) > 1 else None
            return self._cfg_keys(ctx, cat)

        # 4. スコーププレフィックス (oc / room / thread / global)
        scope_kind = ScopeKind.OC
        scoped_rest = args
        if first in _SCOPE_ALIASES:
            scope_kind = _SCOPE_ALIASES[first]
            scoped_rest = args[1:]
            if not scoped_rest:
                if scope_kind == ScopeKind.GLOBAL:
                    if not self._require_owner_cross_oc(ctx):
                        return True
                    return self._cfg_list(ctx, ctx.bot.global_scope, None)
                ctx.reply(
                    f"使い方: !cfg {first} <key> <value> / !cfg {first} unset <key> / !cfg {first} feature <name> <on|off>"
                )
                return True

        target_scope, serr = self._resolve_target_scope(ctx, scope_kind)
        if serr or target_scope is None:
            ctx.reply(f"⚠️ {serr}")
            return True

        return self._cfg_dispatch_on_scope(ctx, target_scope, scoped_rest, is_remote=False)

    def _cfg_dispatch_on_scope(
        self,
        ctx: MessageContext,
        target_scope: ScopeNode,
        rest: List[str],
        *,
        is_remote: bool,
    ) -> bool:
        action = rest[0].lower()

        if action in ("list", "show"):
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.view"):
                    return True
            cat = rest[1].lower() if len(rest) > 1 else None
            return self._cfg_list(ctx, target_scope, cat)

        if action == "set":
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.manage"):
                    return True
            return self._cfg_set(ctx, target_scope, rest[1:])

        if action in ("unset", "reset", "del", "clear"):
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.manage"):
                    return True
            return self._cfg_unset(ctx, target_scope, rest[1:])

        if action in ("feature", "feat"):
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.manage"):
                    return True
            return self._cfg_feature(ctx, target_scope, rest[1:])

        # ショートハンド: `!cfg room luka.auto_intervene off` / `!cfg target s03bc8 ban.kick on`
        if len(rest) >= 2 and target_scope.settings.registry.get(action) is not None:
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.manage"):
                    return True
            return self._cfg_set(ctx, target_scope, rest)

        # カテゴリ名だけ渡された場合は絞り込み一覧
        if action in target_scope.settings.registry.categories() and len(rest) == 1:
            if not is_remote and target_scope.scope_kind != ScopeKind.GLOBAL:
                if not ctx.require_permission("oc.cfg.view"):
                    return True
            return self._cfg_list(ctx, target_scope, action)

        ctx.reply(
            "⚠️ 使い方:\n"
            "!cfg [カテゴリ] - 現在の設定と適用階層を確認\n"
            "!cfg set <key> <value> - OC全体の設定を変更\n"
            "!cfg room <key> <value> - このトークルームだけ上書き\n"
            "!cfg thread <key> <value> - このスレッドだけ上書き\n"
            "!cfg [oc|room|thread] unset <key> - 上書きを解除\n"
            "!cfg [oc|room|thread] feature <name> <on|off> - 機能ON/OFF\n"
            "\n"
            "【オーナー専用・全OC横断】\n"
            "!cfg global <key> <value> - 全OCの既定値を変更 (各OC上書きは維持)\n"
            "!cfg all <key> <value> - 全OC/トーク/スレッドへ強制一括適用\n"
            "!cfg all feature <name> <on|off> - 全OC横断で機能を一括ON/OFF\n"
            "!cfg all unset <key> - 全OCから指定キーの上書きを一括初期化\n"
            "!cfg target <ID> <サブコマンド...> - 別OC/トーク/スレッドをリモート編集 (@ID も可)"
        )
        return True

    def _cfg_all(self, ctx: MessageContext, args: List[str]) -> bool:
        """オーナー専用: 全OC・全トーク・全スレッド横断の一括設定書き換え"""
        if not args:
            ctx.reply(
                "使い方:\n"
                "!cfg all <key> <value> - 全OC/トーク/スレッドへ強制一括適用\n"
                "!cfg all feature <name> <on|off> - 全OC横断で機能を一括ON/OFF\n"
                "!cfg all unset <key> - 全階層から上書きを一括解除"
            )
            return True

        action = args[0].lower()
        rest = args[1:]

        if action in ("unset", "reset", "del", "clear"):
            if not rest:
                ctx.reply("⚠️ 使い方: !cfg all unset <key>")
                return True
            key = rest[0].lower()
            spec = ctx.bot.global_scope.settings.registry.get(key)
            if spec is None:
                ctx.reply(f"❌ 不明な設定キーです: {key}")
                return True
            res = ctx.bot.oc_repo.unset_setting_for_all(
                key,
                actor_mid=ctx.sender_mid,
                actor_name=ctx.sender_name or ctx.sender_mid[:12],
                extra_square_mids=self._known_square_mids(ctx),
            )
            ctx.reply(
                f"🔄 全OC横断で {key} の上書きを解除し、既定値 ({spec.format_value(spec.default)}) へ戻しました。\n"
                f"対象OC: {res.total_ocs}件 (解除: OC {res.affected_ocs} / トーク {res.affected_rooms} / スレッド {res.affected_threads})"
            )
            return True

        if action in ("feature", "feat"):
            features = ctx.bot.global_scope.settings.registry.feature_names()
            if len(rest) < 2:
                ctx.reply(
                    f"⚠️ 使い方: !cfg all feature <name> <on|off>\n機能名: {', '.join(features)}"
                )
                return True
            key = f"feature.{rest[0].lower()}"
            raw_value = rest[1]
        elif action == "set":
            if len(rest) < 2:
                ctx.reply("⚠️ 使い方: !cfg all set <key> <value>")
                return True
            key = rest[0].lower()
            raw_value = " ".join(rest[1:])
        else:
            if len(args) < 2:
                ctx.reply("⚠️ 使い方: !cfg all <key> <value>")
                return True
            key = action
            raw_value = " ".join(rest)

        try:
            res = ctx.bot.oc_repo.apply_setting_to_all(
                key,
                raw_value,
                actor_mid=ctx.sender_mid,
                actor_name=ctx.sender_name or ctx.sender_mid[:12],
                extra_square_mids=self._known_square_mids(ctx),
            )
        except SettingValidationError as exc:
            spec = ctx.bot.global_scope.settings.registry.get(key)
            hint = f"\nヒント: {spec.hint()}" if spec else ""
            ctx.reply(f"❌ {exc}{hint}")
            return True

        spec = ctx.bot.global_scope.settings.registry.get(key)
        disp = spec.format_value(res.value) if spec else str(res.value)
        ctx.reply(
            f"✅ 全OC横断で {key} を {disp} に強制統一しました。\n"
            f"対象OC: {res.total_ocs}件 (上書き解除: OC {res.affected_ocs} / トーク {res.affected_rooms} / スレッド {res.affected_threads})"
        )
        return True

    def _cfg_list(
        self, ctx: MessageContext, scope: Optional[ScopeNode], category: Optional[str]
    ) -> bool:
        if scope is None:
            return True

        resolved_list = scope.settings.all_resolved(category=category)
        if not resolved_list:
            cats = ", ".join(scope.settings.registry.categories())
            ctx.reply(f"⚠️ 該当する設定カテゴリがありません: {category}\nカテゴリ: {cats}")
            return True

        title = f"【設定一覧 ({category or '全カテゴリ'})】"
        lines = [title, f"評価位置: {scope.scope_path}"]
        for item in resolved_list:
            formatted = item.spec.format_value(item.value)
            src = "default" if item.source_id == "default" else item.source_scope.value
            lines.append(f"・{item.key} = {formatted} [{src}]")
        ctx.reply("\n".join(lines))
        return True

    def _cfg_keys(self, ctx: MessageContext, category: Optional[str]) -> bool:
        scope = ctx.scope
        if scope is None:
            return True
        specs = scope.settings.registry.all_specs(category=category)
        lines = [f"【設定キー仕様 ({category or '全カテゴリ'})】"]
        for spec in specs:
            lines.append(f"・{spec.key} ({spec.hint()}) - {spec.description}")
        ctx.reply("\n".join(lines))
        return True

    def _cfg_set(
        self, ctx: MessageContext, target_scope: ScopeNode, args: List[str]
    ) -> bool:
        if len(args) < 2:
            ctx.reply(f"⚠️ 使い方: !cfg {target_scope.scope_kind.value} set <key> <value>")
            return True

        key = args[0].lower()
        raw_value = " ".join(args[1:])
        try:
            parsed = target_scope.set_setting(key, raw_value)
        except SettingValidationError as exc:
            spec = target_scope.settings.registry.get(key)
            hint = f"\nヒント: {spec.hint()}" if spec else ""
            ctx.reply(f"❌ {exc}{hint}")
            return True

        spec = target_scope.settings.registry.get(key)
        disp = spec.format_value(parsed) if spec else str(parsed)
        self._record_audit(ctx, target_scope, "cfg.set", f"{key}={disp}")
        ctx.reply(f"✅ [{target_scope.scope_path}] {key} を {disp} に設定しました。")
        return True

    def _cfg_unset(
        self, ctx: MessageContext, target_scope: ScopeNode, args: List[str]
    ) -> bool:
        if not args:
            ctx.reply(f"⚠️ 使い方: !cfg {target_scope.scope_kind.value} unset <key>")
            return True

        key = args[0].lower()
        removed = target_scope.unset_setting(key)
        if not removed:
            ctx.reply(f"ℹ️ [{target_scope.scope_path}] {key} に個別の上書きは設定されていません。")
            return True

        inherited = target_scope.resolve_setting(key)
        disp = inherited.spec.format_value(inherited.value)
        src = "default" if inherited.source_id == "default" else inherited.source_scope.label
        self._record_audit(ctx, target_scope, "cfg.unset", key)
        ctx.reply(
            f"🔄 [{target_scope.scope_path}] {key} の上書きを解除しました (継承値: {disp} [{src}])。"
        )
        return True

    def _cfg_feature(
        self, ctx: MessageContext, target_scope: ScopeNode, args: List[str]
    ) -> bool:
        features = target_scope.settings.registry.feature_names()
        if len(args) < 2:
            ctx.reply(
                f"⚠️ 使い方: !cfg {target_scope.scope_kind.value} feature <name> <on|off>\n"
                f"機能名: {', '.join(features)}"
            )
            return True

        feat = args[0].lower()
        key = f"feature.{feat}"
        if target_scope.settings.registry.get(key) is None:
            ctx.reply(f"❌ 不明な機能名です: {feat}\n機能名: {', '.join(features)}")
            return True

        return self._cfg_set(ctx, target_scope, [key, args[1]])
