# -*- coding: utf-8 -*-
"""Unit tests for integrated LukaModule logic and Cascade session features."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from line_bot.core.bot import Bot
from line_bot.core.context import MessageContext
from line_bot.core.storage import Role
from line_bot.modules.luka import (
    LukaModule,
    _MAX_REPLY_CHARS,
    _call_cascade_sidecar,
    _reset_cascade_session,
)


class DummyClient:
    def __init__(self):
        self.profile = MagicMock(display_name="MiraBot")
        self.square_helper = MagicMock()
        self.square = MagicMock()
        self.mid = "u1234567890abcdef"

    def start_polling(self, *args, **kwargs):
        pass

    def stop_polling(self):
        pass


class TestLukaModule(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.data_dir = Path(self.temp_dir)
        self.client = DummyClient()
        self.bot = Bot(self.client, data_dir=self.data_dir)
        self.luka = LukaModule(self.bot)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _create_ctx(
        self,
        command: str = "",
        command_args: str = "",
        text: str = "",
        sender_mid: str = "p_sender_1",
        mentions: list = None,
        reply_message_id: str = None,
        thread_mid: str = None,
    ):
        full_text = text
        if command:
            full_text = f"!{command} {command_args}".strip()
        return MessageContext(
            bot=self.bot,
            chat_mid="chat_123",
            square_mid="square_123",
            sender_mid=sender_mid,
            sender_name="Alice",
            message_id="msg_001",
            text=full_text,
            mentions=mentions or [],
            reply_message_id=reply_message_id,
            thread_mid=thread_mid,
        )

    def test_extract_tool_call(self):
        ai_reply = "承知いたしました。カードを作成いたしますね。\n```bot_tool\n!make テストカード\n```"
        talk, cmd = self.luka._extract_tool_call(ai_reply)
        self.assertEqual(talk, "承知いたしました。カードを作成いたしますね。")
        self.assertEqual(cmd, "!make テストカード")

        ai_reply2 = "こんにちは。何かお役に立てることはございますか？"
        talk2, cmd2 = self.luka._extract_tool_call(ai_reply2)
        self.assertEqual(talk2, "こんにちは。何かお役に立てることはございますか？")
        self.assertIsNone(cmd2)

    def test_is_silence_command(self):
        self.assertTrue(self.luka._is_silence_command("!silence"))
        self.assertTrue(self.luka._is_silence_command("!SILENCE"))
        self.assertFalse(self.luka._is_silence_command("!make something"))

    def test_sanitize_output(self):
        repeated = "あ" * 30
        self.assertEqual(
            self.luka._sanitize_output(repeated),
            "それは少しお応えが難しいかもしれません…他のお話をいたしましょうか。",
        )

        long_text = "これはテストの文章です。" * 500
        self.assertGreater(len(long_text), _MAX_REPLY_CHARS)
        sanitized = self.luka._sanitize_output(long_text)
        self.assertTrue(sanitized.endswith("…(長くなってしまうのでここで区切らせていただきますね)"))
        self.assertLessEqual(len(sanitized), _MAX_REPLY_CHARS + 40)

    def test_build_context_prompt(self):
        ctx = self._create_ctx(command="ルカ", command_args="こんにちは！")
        prompt = self.luka._build_context_prompt(ctx, "こんにちは！")
        self.assertIn("名前=Alice", prompt)
        self.assertIn("MID=p_sender_1", prompt)
        self.assertIn("ユーザー: こんにちは！", prompt)
        self.assertIn("[今回のトーンの目安:", prompt)

    @patch("line_bot.modules.luka._reset_cascade_session")
    def test_cmd_reset(self, mock_reset):
        mock_reset.return_value = True
        ctx = self._create_ctx(command="lukareset")
        ctx.reply = MagicMock()

        handled = self.luka.on_message(ctx)
        self.assertTrue(handled)
        mock_reset.assert_called_once_with("chat_123")
        ctx.reply.assert_called_once()
        self.assertIn("リフレッシュ", ctx.reply.call_args[0][0])

    @patch("line_bot.modules.luka._reset_cascade_session")
    def test_cmd_reset_thread(self, mock_reset):
        mock_reset.return_value = True
        ctx = self._create_ctx(command="ルカリセット", thread_mid="thread_456")
        ctx.reply = MagicMock()

        handled = self.luka.on_message(ctx)
        self.assertTrue(handled)
        mock_reset.assert_called_once_with("thread_456")

    def test_trigger_commands(self):
        # !ルカ, !luka, !ルカ2, !luka2 すべてに反応すること
        for cmd in ["ルカ", "luka", "ルカ2", "luka2"]:
            ctx = self._create_ctx(command=cmd, command_args="テスト", sender_mid=f"u_{cmd}")
            with patch.object(self.luka, "_cmd_luka", return_value=True) as mock_cmd:
                self.assertTrue(self.luka.on_message(ctx), f"Failed on command {cmd}")
                mock_cmd.assert_called_once()

        # 無関係なコマンドには反応しない
        ctx_other = self._create_ctx(command="othercmd", command_args="テスト", sender_mid="u_other")
        with patch.object(self.luka, "_cmd_luka", return_value=True) as mock_cmd:
            self.assertFalse(self.luka.on_message(ctx_other))
            mock_cmd.assert_not_called()

    def test_mention_trigger(self):
        # 1. Square member MID でのメンション判定
        with patch.object(self.bot, "get_my_square_member_mid", return_value="p_bot_mid"):
            ctx = self._create_ctx(
                text="@MiraBot 今日は何日？",
                mentions=[{"M": "p_bot_mid", "S": "0", "E": "8"}],
            )
            with patch.object(self.luka, "_cmd_luka", return_value=True) as mock_cmd:
                self.assertTrue(self.luka.on_message(ctx))
                mock_cmd.assert_called_once_with(ctx, "今日は何日？")

        # 2. 表示名フォールバックでのメンション判定
        self.client.profile.display_name = "MiraBot"
        ctx2 = self._create_ctx(text="@MiraBot お話ししよう", sender_mid="p_sender_2")
        with patch.object(self.luka, "_cmd_luka", return_value=True) as mock_cmd:
            self.assertTrue(self.luka.on_message(ctx2))
            mock_cmd.assert_called_once_with(ctx2, "お話ししよう")

    def test_reply_trigger(self):
        self.luka._own_message_ids.append("msg_bot_prev")
        ctx = self._create_ctx(text="そうなんだ！", reply_message_id="msg_bot_prev")
        with patch.object(self.luka, "_cmd_luka", return_value=True) as mock_cmd:
            self.assertTrue(self.luka.on_message(ctx))
            mock_cmd.assert_called_once_with(ctx, "そうなんだ！")

    @patch("urllib.request.urlopen")
    def test_call_cascade_sidecar_mock(self, mock_urlopen):
        lines = [
            json.dumps({"type": "partial_text", "text": "少々お待ちくださいね。"}).encode("utf-8") + b"\n",
            json.dumps({
                "type": "done",
                "text": "お待たせいたしました。",
                "cascadeId": "cas-123",
                "images": [{"path": "/tmp/test.jpg", "mimeType": "image/jpeg"}],
            }).encode("utf-8") + b"\n",
        ]
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        received_partial = []
        text, images = _call_cascade_sidecar(
            "sess_1", "こんにちは", on_partial_text=lambda t: received_partial.append(t)
        )
        self.assertEqual(received_partial, ["少々お待ちくださいね。"])
        self.assertEqual(text, "お待たせいたしました。")
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["path"], "/tmp/test.jpg")

    @patch("line_bot.modules.luka._call_cascade_sidecar")
    def test_run_ai_turn_with_streaming_and_image(self, mock_sidecar):
        def fake_sidecar(session_id, message, identity_text=None, owner=False, reset=False, on_partial_text=None, timeout_sec=None):
            if on_partial_text:
                on_partial_text("承知いたしました。イラストを描いてみますね。")
            return ("完成いたしました。", [{"path": "/tmp/cat.jpg"}])

        mock_sidecar.side_effect = fake_sidecar
        ctx = self._create_ctx(command="ルカ", command_args="猫の画像作って")
        self.bot.client.send_image = MagicMock()
        self.luka._reply_as_luka = MagicMock()

        orig_exists = os.path.exists
        with patch("os.path.exists", side_effect=lambda p: True if p == "/tmp/cat.jpg" else orig_exists(p)):
            self.luka._run_ai_turn(ctx, "猫の画像作って")

        self.assertEqual(self.luka._reply_as_luka.call_count, 2)
        first_text = self.luka._reply_as_luka.call_args_list[0][0][1]
        second_text = self.luka._reply_as_luka.call_args_list[1][0][1]
        self.assertEqual(first_text, "承知いたしました。イラストを描いてみますね。")
    def test_run_tool_command_make(self):
        # AIが ```bot_tool\n!make テストカード\n``` を返したときに common モジュールへ委譲されるか検証
        mock_common = MagicMock()
        mock_common.name = "common"
        with patch.object(self.bot, "get_module", return_value=mock_common):
            ctx = self._create_ctx(command="ルカ", command_args="カード作って")
            self.luka._run_tool_command(ctx, "!make テストカード")
            mock_common.on_message.assert_called_once()
            called_ctx = mock_common.on_message.call_args[0][0]
            self.assertEqual(called_ctx.command, "make")
            self.assertEqual(called_ctx.command_args, "テストカード")


if __name__ == "__main__":
    unittest.main()
