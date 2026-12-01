# -*- coding: utf-8 -*-
"""
Square Member Helper

receiveMessage イベントの sender_display_name はほぼ常に空
(実機検証: 200件中 44件のメッセージのうち43件で null)なので、
getSquareMember から表示名を引き直すためのユーティリティ。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from linepy.base import BaseClient


def get_member_display_name(client: "BaseClient", member_mid: str) -> str:
    """
    Square メンバーの表示名を取得する。

    Args:
        client: BaseClient インスタンス (bot.client)
        member_mid: 対象メンバーの SquareMemberMid

    Returns:
        表示名。取得できなければ "???"。
    """
    try:
        result = client.square.getSquareMember(squareMemberMid=member_mid)
    except Exception:
        return "???"

    member = result.square_member if result else None
    if member is None or not member.display_name:
        return "???"
    return member.display_name
