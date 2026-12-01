# -*- coding: utf-8 -*-
"""
Common module for LINE OC Bot

雑多な汎用コマンドを乗せていくためのモジュール。
特定の機能(join, admin, ban等)に属さないコマンドはここに追加していく。
"""

import io
import logging
import re

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.helpers.card_generator import CardContent, CardGenerator
from line_bot.helpers.square_image import get_square_member_image

logger = logging.getLogger("line_bot.common")

# フォント読み込みを使い回すためモジュール単位で1つだけ生成する
_card_generator: CardGenerator = None


def _get_card_generator() -> CardGenerator:
    global _card_generator
    if _card_generator is None:
        _card_generator = CardGenerator()
    return _card_generator


class CommonModule(BaseModule):
    """
    汎用コマンドモジュール

    Commands:
        !ping - 疎通確認
        !hello - 挨拶を返す
        !make <text> - 自分の名前・アイコンでカード画像を生成して送信
        !make (リプライ) - リプライ先メッセージの投稿者・本文でカード画像を生成して送信
        !tiket <招待URLを含む文章> - 貼り付けた文章からOC招待チケットだけ抽出して返す
        !thread (メッセージにリプライして) - そのメッセージのスレッドを
            解決/新規作成し、Botがそのスレッドの監視(ポーリング)を開始する
    """

    name = "common"
    description = "汎用コマンド"

    # https://line.me/ti/g2/<ticket>?... からチケット部分だけ抜き出す
    _TICKET_PATTERN = re.compile(r"line\.me/ti/g2/([A-Za-z0-9_-]+)")

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False

        cmd = ctx.command.lower()

        if cmd == "ping":
            if not ctx.require_permission("common.basic"):
                return True
            return self._cmd_ping(ctx)
        if cmd == "hello":
            if not ctx.require_permission("common.basic"):
                return True
            return self._cmd_hello(ctx)
        if cmd == "make":
            if not ctx.require_permission("common.make"):
                return True
            return self._cmd_make(ctx)
        if cmd in ("ticket", "tiket"):
            if not ctx.require_permission("common.basic"):
                return True
            return self._cmd_tiket(ctx)
        if cmd == "thread":
            if not ctx.require_permission("common.basic"):
                return True
            return self._cmd_thread(ctx)

        return False

    def _cmd_ping(self, ctx: MessageContext) -> bool:
        ctx.reply("pong")
        return True

    def _cmd_hello(self, ctx: MessageContext) -> bool:
        """!hello - 送信者の名前をつけて挨拶を返す"""
        try:
            name = ctx.sender_name or "名無し"
            ctx.reply(f"Hello, {name}！")
        except Exception as e:
            logger.exception("!hello コマンドの返信に失敗: %s", e)
        return True

    def _cmd_tiket(self, ctx: MessageContext) -> bool:
        """!tiket <招待URLを含む文章> - OC招待チケットだけ抽出して返す"""
        args = ctx.command_args.strip()
        if not args:
            ctx.reply("使い方: !tiket <招待リンクを含む文章を貼り付け>")
            return True

        tickets = self._TICKET_PATTERN.findall(args)
        if not tickets:
            ctx.reply("⚠️ 招待チケットが見つかりませんでした(line.me/ti/g2/... の形式のリンクが必要です)")
            return True

        if len(tickets) == 1:
            ctx.reply(f"🎫 チケット: {tickets[0]}")
        else:
            lines = "\n".join(f"{i}. {t}" for i, t in enumerate(tickets, start=1))
            ctx.reply(f"🎫 チケット ({len(tickets)}件):\n{lines}")
        return True

    def _cmd_thread(self, ctx: MessageContext) -> bool:
        """
        !thread (メッセージにリプライして)
        - リプライ先メッセージのスレッドを解決/新規作成し、Botがそのスレッド
          の監視(ポーリング)を開始する。これをやっておかないと、スレッド内
          での発言はBotに一切認識されない(通常チャットの監視とは別物のため)。
        """
        if not ctx.reply_message_id:
            ctx.reply("使い方: スレッド化したい/Botに来てほしいメッセージにリプライして !thread")
            return True

        thread_mid = ctx.bot.get_or_create_thread(ctx.chat_mid, ctx.reply_message_id)
        if not thread_mid:
            ctx.reply("⚠️ スレッドの解決に失敗しました")
            return True

        ctx.bot.watch_thread(ctx.chat_mid, thread_mid)
        ctx.reply(f"🧵 スレッドに来たよ！ここから先の発言にも反応するね\nthread_mid: {thread_mid[:16]}...")
        return True

    def _cmd_make(self, ctx: MessageContext) -> bool:
        """!make <text> / リプライ + !make でカード画像を生成して送信"""
        args = ctx.command_args.strip()

        if args:
            # "!make <text>" -> 自分のメッセージとして生成
            text = args
            target_mid = ctx.sender_mid
            target_name = ctx.sender_name
        elif ctx.reply_message_id:
            # リプライ先メッセージの情報を使って生成
            # (キャッシュに無ければチャット履歴を最大5000件遡って検索する)
            found = ctx.bot.find_message(ctx.chat_mid, ctx.reply_message_id, limit=5000)
            if not found:
                ctx.reply("⚠️ リプライ元のメッセージが見つかりませんでした")
                return True
            text = found.get("text") or ""
            target_mid = found.get("sender_mid") or ""
            target_name = found.get("sender_name") or "???"
        else:
            ctx.reply("使い方: !make <text> または、画像化したいメッセージにリプライして !make")
            return True

        if not text:
            ctx.reply("⚠️ テキストが空です")
            return True

        try:
            image_bytes = get_square_member_image(ctx.bot.client, ctx.square_mid, target_mid)
        except Exception as e:
            logger.warning("プロフィール画像の取得に失敗: %s", e)
            ctx.reply(f"⚠️ プロフィール画像の取得に失敗しました: {e}")
            return True

        try:
            content = CardContent(
                image_path=io.BytesIO(image_bytes),
                text=text,
                name=target_name,
                card_id=target_mid,
            )
            card_image = _get_card_generator().generate(content)

            buf = io.BytesIO()
            card_image.save(buf, format="PNG")
            buf.seek(0)

            ctx.bot.client.send_image(ctx.chat_mid, buf.getvalue())
        except Exception as e:
            logger.exception("カード画像の生成/送信に失敗: %s", e)
            ctx.reply(f"⚠️ カード画像の生成に失敗しました: {e}")

        return True
