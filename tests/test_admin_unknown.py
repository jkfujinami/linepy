# -*- coding: utf-8 -*-
"""Unit tests for AdminModule unknown command threading foundation."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from line_bot.core.bot import Bot
from line_bot.core.context import MessageContext
from line_bot.core.storage import Role
from line_bot.modules.admin import AdminModule


class DummyClient:
    def __init__(self):
        self.profile = MagicMock(display_name="MiraBot")
        self.square_helper = MagicMock()
        self.square = MagicMock()
        self.mid = "u1234567890abcdef"


class TestAdminUnknown(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.data_dir = Path(self.temp_dir)
        self.client = DummyClient()
        self.bot = Bot(self.client, data_dir=self.data_dir)
        self.admin = AdminModule(self.bot)

        # OWNER権限を設定
        self.square_mid = "s_square_1"
        self.owner_mid = "p_owner"
        storage = self.bot.get_square_storage(self.square_mid)
        storage.set_role(self.owner_mid, Role.OWNER)

    def tearDown(self):
        # 起動中の全スレッドを停止
        with self.admin._unknown_lock:
            for w in self.admin._unknown_workers.values():
                w["stop_event"].set()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _create_ctx(self, text: str, sender_mid: str = "p_owner", mentions=None):
        ctx = MessageContext(
            bot=self.bot,
            chat_mid="m_chat_1",
            square_mid=self.square_mid,
            sender_mid=sender_mid,
            sender_name="OwnerUser",
            message_id="msg_1",
            text=text,
            mentions=mentions,
        )
        return ctx

    def test_permission_denied_for_non_owner(self):
        ctx = self._create_ctx("!unknown start m_chat_target", sender_mid="p_regular_user")
        res = self.admin.on_message(ctx)
        self.assertFalse(res)

    def test_unknown_no_args_shows_usage(self):
        ctx = self._create_ctx("!unknown")
        res = self.admin.on_message(ctx)
        self.assertTrue(res)
        self.client.square_helper.sendMessage.assert_called()
        call_text = self.client.square_helper.sendMessage.call_args[1]["text"]
        self.assertIn("使い方", call_text)

    def test_unknown_start_and_stop_lifecycle(self):
        target_mid = "m_chat_123"
        ctx_start = self._create_ctx(f"!unknown start {target_mid}")

        # 開始
        res = self.admin.on_message(ctx_start)
        self.assertTrue(res)
        self.assertIn(target_mid, self.admin._unknown_workers)
        worker = self.admin._unknown_workers[target_mid]
        self.assertTrue(worker["thread"].is_alive())

        # 重複開始の防止
        res_dup = self.admin.on_message(ctx_start)
        self.assertTrue(res_dup)
        dup_text = self.client.square_helper.sendMessage.call_args[1]["text"]
        self.assertIn("既に実行中", dup_text)

        # ステータス確認
        ctx_status = self._create_ctx("!unknown status")
        self.admin.on_message(ctx_status)
        status_text = self.client.square_helper.sendMessage.call_args[1]["text"]
        self.assertIn(target_mid, status_text)

        # 停止
        ctx_stop = self._create_ctx(f"!unknown stop {target_mid}")
        res_stop = self.admin.on_message(ctx_stop)
        self.assertTrue(res_stop)
        self.assertTrue(worker["stop_event"].is_set())

        # スレッドの終了待機
        worker["thread"].join(timeout=2.0)
        self.assertFalse(worker["thread"].is_alive())

    def test_unknown_start_default_current_chat(self):
        ctx_start = self._create_ctx("!unknown start")
        res = self.admin.on_message(ctx_start)
        self.assertTrue(res)
        self.assertIn("m_chat_1", self.admin._unknown_workers)
        worker = self.admin._unknown_workers["m_chat_1"]
        self.assertTrue(worker["thread"].is_alive())

        # 単一停止 (引数なしで現在の部屋が止まる)
        ctx_stop = self._create_ctx("!unknown stop")
        res_stop = self.admin.on_message(ctx_stop)
        self.assertTrue(res_stop)
        worker["thread"].join(timeout=2.0)
        self.assertFalse(worker["thread"].is_alive())

    def test_unknown_stop_all(self):
        # 2つのワーカーを起動
        ctx1 = self._create_ctx("!unknown start m_chat_A")
        ctx2 = self._create_ctx("!unknown start m_chat_B")
        self.admin.on_message(ctx1)
        self.admin.on_message(ctx2)

        self.assertEqual(len(self.admin._unknown_workers), 2)

        # stop all
        ctx_stop_all = self._create_ctx("!unknown stop all")
        self.admin.on_message(ctx_stop_all)
        call_text = self.client.square_helper.sendMessage.call_args[1]["text"]
        self.assertIn("全てのスレッド", call_text)

        # 両方停止していること
        for w in list(self.admin._unknown_workers.values()):
            w["thread"].join(timeout=2.0)
            self.assertFalse(w["thread"].is_alive())


if __name__ == "__main__":
    unittest.main()
