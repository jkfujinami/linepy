# -*- coding: utf-8 -*-
"""
Join Module - OC参加・監視追加機能

Usage:
    !join <ticket> [displayName] [code]
    !update - 参加待機中のOCをチェックして入室済みならPollingに追加
    !pending - 参加待機中リストを表示
"""

from pathlib import Path

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.core.watch_storage import WatchStorage

# line_bot/assets/IMG_0001.jpg, resolved relative to this file so it works
# regardless of where the repo is checked out.
DEFAULT_PROFILE_IMAGE = Path(__file__).resolve().parent.parent / "assets" / "IMG_0001.jpg"


class JoinModule(BaseModule):
    """OC参加モジュール"""

    name = "join"
    priority = 50

    def __init__(self, bot):
        super().__init__(bot)
        self.watch_storage = getattr(bot, "watch_storage", None) or WatchStorage()

    def on_message(self, ctx: MessageContext) -> bool:
        if ctx.command == "join":
            if not ctx.require_permission("join.manage"):
                return True
            return self._handle_join_command(ctx)
        elif ctx.command == "update":
            if not ctx.require_permission("join.manage"):
                return True
            return self._handle_update_command(ctx)
        elif ctx.command == "pending":
            if not ctx.require_permission("join.manage"):
                return True
            return self._handle_pending_command(ctx)
        return False

    def _handle_join_command(self, ctx: MessageContext) -> bool:
        """!join コマンド処理"""
        args = ctx.command_args.split() if ctx.command_args else []

        if not args:
            ctx.reply("使い方: !join <ticket> [code]")
            return True

        ticket = args[0]
        join_code = args[1] if len(args) > 1 else ""

        self._handle_join(ctx, ticket, join_code)
        return True

    def _handle_join(self, ctx: MessageContext, ticket: str, join_code: str):
        """参加処理"""
        try:
            helper = ctx.bot.client.square_helper
            result = helper.joinSquareByInvitationTicket(
                InvitationTicket=ticket,
                displayName="Mira",
                profileImagePath=str(DEFAULT_PROFILE_IMAGE),
                defaultApprovalMessage="I'm Mira!よろしくお願いします！",
                defaultJoinCode=join_code,
            )

            status = result["status"]
            message = result["message"]
            chat_mid = result["chat_mid"]
            square_mid = result["square_mid"]
            square_name = result["square_name"]
            chat_name = result["chat_name"]

            # 結果を通知(1ブロック1メッセージに集約する)
            if status == "JOINED":
                newly_watched = self._add_to_watch(ctx, chat_mid)
                suffix = "\n👁️ 監視を開始しました" if newly_watched else ""
                ctx.reply(f"✅ {message}{suffix}")

            elif status == "ALREADY_MEMBER":
                # 既に参加済みでも監視に追加
                newly_watched = self._add_to_watch(ctx, chat_mid)
                suffix = "\n👁️ 監視を開始しました" if newly_watched else ""
                ctx.reply(f"ℹ️ {message}{suffix}")

            elif status == "PENDING":
                self.watch_storage.add_pending(
                    square_mid=square_mid,
                    chat_mid=chat_mid,
                    square_name=square_name,
                    chat_name=chat_name,
                )
                ctx.reply(f"📨 {message}\n⏳ 待機リストに追加しました。!update で入室チェックできます。")

            elif status == "CODE_REQUIRED":
                ctx.reply(f"🔐 {message}\n使い方: !join <ticket> <displayName> <code>")

            else:  # ERROR
                ctx.reply(f"❌ {message}")

        except Exception as e:
            ctx.reply(f"❌ エラー: {e}")

    def _handle_update_command(self, ctx: MessageContext) -> bool:
        """!update コマンド - 待機リストをチェック"""
        pending_list = self.watch_storage.get_pending()

        if not pending_list:
            ctx.reply("📭 待機リストは空です")
            return True

        ctx.reply(f"🔄 {len(pending_list)}件の待機中OCをチェック中...")

        # 件数分の個別メッセージを送るとログが大量に流れてしまうため、
        # ループ中はメッセージを送らずに結果を集約し、最後に1通でまとめる。
        joined_names = []
        error_lines = []
        still_pending = 0

        for item in pending_list:
            square_mid = item["square_mid"]
            chat_mid = item["chat_mid"]
            chat_name = item["chat_name"]

            try:
                # 入室確認: getSquareMembers で自分がいるかチェック
                if self._check_membership(ctx, square_mid):
                    # 入室済み → 監視に追加
                    self.watch_storage.move_pending_to_watched(chat_mid)
                    self._add_to_polling(ctx, chat_mid)
                    joined_names.append(chat_name)
                else:
                    still_pending += 1
            except Exception as e:
                error_lines.append(f"{chat_name}: {e}")
                still_pending += 1

        lines = [f"📊 結果: 入室={len(joined_names)}, 待機中={still_pending}"]
        if joined_names:
            lines.append("✅ 入室確認:")
            lines.extend(f"  • {name}" for name in joined_names)
        if error_lines:
            lines.append("⚠️ チェック失敗:")
            lines.extend(f"  • {line}" for line in error_lines)

        ctx.reply("\n".join(lines))
        return True

    def _check_membership(self, ctx: MessageContext, square_mid: str) -> bool:
        """Squareのメンバーかどうかをチェック"""
        try:
            square = ctx.bot.client.square

            # getSquare で自分のメンバーシップ情報を取得
            res = square.getSquare(square_mid)

            if res and res.my_membership:
                state = res.my_membership.membership_state
                # state == 2 は JOINED
                return state == 2
            return False
        except Exception as e:
            # エラーの場合は未参加とみなす
            error_str = str(e).lower()
            if "not a member" in error_str or "メンバーではありません" in str(e):
                return False
            raise

    def _handle_pending_command(self, ctx: MessageContext) -> bool:
        """!pending コマンド - 待機リストを表示"""
        pending_list = self.watch_storage.get_pending()

        if not pending_list:
            ctx.reply("📭 待機リストは空です")
            return True

        lines = [f"⏳ 待機中: {len(pending_list)}件"]
        for item in pending_list:
            lines.append(f"  • {item['square_name']} / {item['chat_name']}")

        ctx.reply("\n".join(lines))
        return True

    def _add_to_watch(self, ctx: MessageContext, chat_mid: str) -> bool:
        """監視リストに追加 & Pollingに追加。新規に追加したら True を返す
        (メッセージ送信は呼び出し側で1通にまとめて行う。ここでは送らない)"""
        if not chat_mid:
            return False

        # ストレージに追加
        self.watch_storage.add_watched(chat_mid)

        # Pollingに追加
        return self._add_to_polling(ctx, chat_mid)

    def _add_to_polling(self, ctx: MessageContext, chat_mid: str) -> bool:
        """Pollingに動的追加。新規に追加したら True を返す(メッセージは送らない)"""
        bot = ctx.bot

        # 既に監視中ならスキップ
        if chat_mid in bot.watched_chats:
            return False

        # Bot の watched_chats に追加
        bot.watched_chats.append(chat_mid)

        # 実行中の Polling に動的追加
        if hasattr(bot.client, 'polling') and bot.client.polling:
            bot.client.polling.add_watched_chat(chat_mid)
            return True

        return False
