# -*- coding: utf-8 -*-
"""
Mention Helper

Square チャットでのメンション作成・分割送信ユーティリティ。
実機検証済み仕様:
- 1メッセージあたりのメンション上限: 20件 (21件目からサーバで400エラー)
- メンバーリストを渡すことで、20件ごとに自動チャンク化し、
  contentMetadata に MENTION / SILENTLY_UNSENT / UNSENT を付与して送信する。
"""

import json
import logging
import time
from typing import Any, List, Optional, Sequence, Tuple

logger = logging.getLogger("line_bot.mention")

DEFAULT_MENTION_CHUNK_SIZE = 20  # 実機検証済み: 21件以上で400エラー
DEFAULT_MAX_CHAT_MEMBERS = 500   # 取得メンバー上限のデフォルト


def get_square_chat_member_mids(
    client: Any,
    chat_mid: str,
    max_members: int = DEFAULT_MAX_CHAT_MEMBERS,
) -> List[str]:
    """
    Square チャットの全メンバーMIDリストを取得する。

    Args:
        client: BaseClient インスタンス (bot.client)
        chat_mid: SquareChatMid (m...)
        max_members: 取得する最大メンバー数 (デフォルト 500)

    Returns:
        メンバーMID (square_member_mid) のリスト
    """
    all_mids: List[str] = []
    continuation_token = None

    while True:
        resp = client.square.getSquareChatMembers(
            squareChatMid=chat_mid,
            continuationToken=continuation_token,
            limit=200,
        )
        members = resp.square_chat_members if resp and resp.square_chat_members else []
        all_mids.extend(m.square_member_mid for m in members)
        continuation_token = resp.continuation_token if resp else None
        if not continuation_token or len(all_mids) >= max_members:
            break

    return all_mids[:max_members]


def send_all_mention(
    client: Any,
    chat_mid: str,
    member_mids: Sequence[str],
    prefix_text: str = "📢",
    chunk_size: int = DEFAULT_MENTION_CHUNK_SIZE,
    delay: float = 0.1,
    text: str = "​",
    silently_unsent: bool = True,
    unsent: bool = True,
    stop_event: Optional[Any] = None,
) -> Tuple[int, int]:
    """
    指定されたメンバーリストに対して、20件ずつ分割してメンションを送信する。

    Args:
        client: BaseClient インスタンス (bot.client)
        chat_mid: 送信先 SquareChatMid
        member_mids: メンション対象の square_member_mid リスト
        prefix_text: メッセージ接頭辞 (例: "📢")
        chunk_size: 1通あたりのメンション数 (デフォルト 20)
        delay: チャンク間の待機秒数 (連投制限対策、デフォルト 0.1)
        text: メッセージ本文 (デフォルトは不可視スペース "​")
        silently_unsent: contentMetadata に SILENTLY_UNSENT="true" を付与するか
        unsent: contentMetadata に UNSENT="true" を付与するか
        stop_event: 中断判定用の threading.Event (オプション)

    Returns:
        (sent_count, failed_count) のタプル
    """
    if not member_mids:
        return 0, 0

    chunks = [
        member_mids[i : i + chunk_size]
        for i in range(0, len(member_mids), chunk_size)
    ]

    sent = 0
    failed = 0

    for idx, chunk in enumerate(chunks):
        if stop_event and stop_event.is_set():
            logger.info("[mention] send_all_mention interrupted by stop_event (%d/%d sent)", sent, len(chunks))
            break

        prefix = f"{prefix_text} ({idx + 1}/{len(chunks)}) " if len(chunks) > 1 else f"{prefix_text} "
        token = "@"
        mentionees = []
        offset = len(prefix)
        for mid in chunk:
            mentionees.append({"S": str(offset), "E": str(offset + len(token)), "M": mid})
            offset += len(token)

        metadata_dict = {"MENTION": json.dumps({"MENTIONEES": mentionees}, ensure_ascii=False)}
        if silently_unsent:
            metadata_dict["SILENTLY_UNSENT"] = "true"
        if unsent:
            metadata_dict["UNSENT"] = "true"

        try:
            client.square.sendSquareMessage(
                squareChatMid=chat_mid,
                text=text,
                contentType=0,
                contentMetadata=metadata_dict,
            )
            sent += 1
        except Exception as e:
            logger.warning("[mention] chunk %d/%d failed: %s", idx + 1, len(chunks), e)
            failed += 1

        if delay > 0 and idx + 1 < len(chunks):
            if stop_event and hasattr(stop_event, "wait"):
                if stop_event.wait(timeout=delay):
                    break
            else:
                time.sleep(delay)

    return sent, failed
