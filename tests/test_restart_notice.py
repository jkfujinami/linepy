# -*- coding: utf-8 -*-
"""Unit tests for Bot restart notification.

(!agy モジュールは廃止されたため、AgyModule 関連のテストは削除済み。
 オーナーの改修機能は modules/luka.py の特権セッション経由に統合された。)
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from line_bot.core.bot import Bot


class DummyClient:
    def __init__(self):
        self.profile = MagicMock(display_name="TestBot")
        self.square_helper = MagicMock()
        self.square = MagicMock()
        self.polling = MagicMock()

    def start_polling(self, *args, **kwargs):
        pass

    def stop_polling(self):
        pass


class TestRestartNotification(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.data_dir = Path(self.temp_dir)
        self.client = DummyClient()
        self.bot = Bot(self.client, data_dir=self.data_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_schedule_and_check_restart_notice(self):
        chat_mid = "m1234567890abcdef"
        sender_mid = "u1234567890abcdef"
        custom_msg = "起動しましたテスト"

        # 予約
        self.bot.schedule_restart_notice(
            chat_mid=chat_mid,
            sender_mid=sender_mid,
            message=custom_msg,
        )

        notice_file = self.data_dir / "restart_notice.json"
        self.assertTrue(notice_file.exists())

        with open(notice_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["chat_mid"], chat_mid)
        self.assertEqual(data["sender_mid"], sender_mid)
        self.assertEqual(data["message"], custom_msg)

        # チェック＆送信
        with patch("threading.Thread") as mock_thread:
            self.bot._check_restart_notice()
            # ファイルが削除されていること
            self.assertFalse(notice_file.exists())
            # スレッドが起動されたこと
            mock_thread.assert_called_once()
            target_fn = mock_thread.call_args[1]["target"]

            # スレッド内処理を実行してみる
            with patch("time.sleep"):
                target_fn()
            self.client.square_helper.sendMessage.assert_called_once_with(
                squareChatMid=chat_mid,
                text=custom_msg,
                appendRandomId=True,
            )

    def test_check_restart_notice_with_random_default(self):
        chat_mid = "m_default_test"
        self.bot.schedule_restart_notice(chat_mid=chat_mid)

        with patch("threading.Thread") as mock_thread:
            self.bot._check_restart_notice()
            target_fn = mock_thread.call_args[1]["target"]
            with patch("time.sleep"):
                target_fn()

            self.client.square_helper.sendMessage.assert_called_once()
            args, kwargs = self.client.square_helper.sendMessage.call_args
            self.assertEqual(kwargs["squareChatMid"], chat_mid)
            self.assertIn(kwargs["text"], self.bot._DEFAULT_RESTART_MESSAGES)


if __name__ == "__main__":
    unittest.main()
