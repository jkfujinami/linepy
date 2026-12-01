# -*- coding: utf-8 -*-
"""Unit tests for mention helper module."""

import json
import threading
import unittest
from unittest.mock import MagicMock

from line_bot.helpers.mention import (
    DEFAULT_MENTION_CHUNK_SIZE,
    get_square_chat_member_mids,
    send_all_mention,
)


class TestMentionHelper(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()

    def test_get_square_chat_member_mids_pagination(self):
        # 2ページ分のレスポンスをシミュレート
        resp1 = MagicMock(
            square_chat_members=[
                MagicMock(square_member_mid=f"p_member_{i}") for i in range(200)
            ],
            continuation_token="token_page_2",
        )
        resp2 = MagicMock(
            square_chat_members=[
                MagicMock(square_member_mid=f"p_member_{i}") for i in range(200, 250)
            ],
            continuation_token=None,
        )
        self.client.square.getSquareChatMembers.side_effect = [resp1, resp2]

        mids = get_square_chat_member_mids(self.client, "m_chat_1", max_members=500)
        self.assertEqual(len(mids), 250)
        self.assertEqual(mids[0], "p_member_0")
        self.assertEqual(mids[-1], "p_member_249")
        self.assertEqual(self.client.square.getSquareChatMembers.call_count, 2)

    def test_get_square_chat_member_mids_max_members_limit(self):
        resp = MagicMock(
            square_chat_members=[
                MagicMock(square_member_mid=f"p_member_{i}") for i in range(200)
            ],
            continuation_token="token_more",
        )
        self.client.square.getSquareChatMembers.return_value = resp

        mids = get_square_chat_member_mids(self.client, "m_chat_1", max_members=150)
        self.assertEqual(len(mids), 150)

    def test_send_all_mention_empty(self):
        sent, failed = send_all_mention(self.client, "m_chat_1", [])
        self.assertEqual(sent, 0)
        self.assertEqual(failed, 0)
        self.client.square.sendSquareMessage.assert_not_called()

    def test_send_all_mention_single_chunk(self):
        members = [f"p_mem_{i}" for i in range(5)]
        sent, failed = send_all_mention(
            self.client,
            "m_chat_1",
            members,
            prefix_text="📢 おしらせ",
            delay=0.0,
        )
        self.assertEqual(sent, 1)
        self.assertEqual(failed, 0)
        self.client.square.sendSquareMessage.assert_called_once()

        kwargs = self.client.square.sendSquareMessage.call_args[1]
        self.assertEqual(kwargs["squareChatMid"], "m_chat_1")
        self.assertEqual(kwargs["text"], "​")
        self.assertEqual(kwargs["contentType"], 0)

        meta = kwargs["contentMetadata"]
        self.assertEqual(meta["SILENTLY_UNSENT"], "true")
        self.assertEqual(meta["UNSENT"], "true")

        mention_data = json.loads(meta["MENTION"])
        mentionees = mention_data["MENTIONEES"]
        self.assertEqual(len(mentionees), 5)
        for i, item in enumerate(mentionees):
            self.assertEqual(item["M"], f"p_mem_{i}")
            # オフセットが正しいこと (S < E)
            self.assertLess(int(item["S"]), int(item["E"]))

    def test_send_all_mention_multiple_chunks(self):
        members = [f"p_mem_{i}" for i in range(45)]
        sent, failed = send_all_mention(
            self.client,
            "m_chat_1",
            members,
            chunk_size=20,
            delay=0.0,
        )
        # 45件 -> 20件, 20件, 5件の計3回
        self.assertEqual(sent, 3)
        self.assertEqual(failed, 0)
        self.assertEqual(self.client.square.sendSquareMessage.call_count, 3)

    def test_send_all_mention_stop_event(self):
        stop_event = threading.Event()
        stop_event.set()  # 事前にセットしておく

        members = [f"p_mem_{i}" for i in range(30)]
        sent, failed = send_all_mention(
            self.client,
            "m_chat_1",
            members,
            stop_event=stop_event,
            delay=0.0,
        )
        self.assertEqual(sent, 0)
        self.client.square.sendSquareMessage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
