# -*- coding: utf-8 -*-
"""
Square Image Helper

Square(OpenChat)のメンバー画像や任意の画像オブジェクトを取得するための
ユーティリティ。取得した画像は CardGenerator 等の image_path / バイナリ入力
として利用する想定。
"""

from __future__ import annotations

import httpx

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from linepy.base import BaseClient

# 実機キャプチャで確認した OBS ホスト。メッセージ/チャット画像 (message_id
# 等の obj_id を持つもの) はこちら。認証ヘッダが必要。
OBS_DOMAIN = "obs-jp.line-apps.com"

# プロフィール画像 (profile_image_obs_hash) は上記 OBS とは別の公開CDN。
# 実機検証済み: 認証ヘッダなしで 200 が返る。
# (obs-jp の /r/g2/m/{hash} にプロフィール画像のハッシュを投げると 403 になる
#  ことを確認済み -- エンドポイントが違うだけで、認証ヘッダの有無は無関係)
PROFILE_CDN_DOMAIN = "profile.line-scdn.net"


def get_image(client: "BaseClient", obj_id: str) -> bytes:
    """
    任意の画像オブジェクトを OBS から取得する。

    Args:
        client: BaseClient インスタンス (bot.client)
        obj_id: 画像を特定するID (profile_image_obs_hash など)

    Returns:
        画像のバイナリデータ
    """
    if not client.auth_token:
        raise RuntimeError("Not logged in")

    url = f"https://{OBS_DOMAIN}/r/g2/m/{obj_id}"
    headers = {
        "User-Agent": client.request.user_agent,
        "X-Line-Mid": client.mid,
        "X-Line-Access": client.auth_token,
        "Accept-Language": "ja",
        "X-Line-Application": client.app_name,
        "x-lal": "ja_JP",
    }

    response = client.request.get(url, headers=headers)
    response.raise_for_status()
    return response.content


def get_square_member_image(client: "BaseClient", square_mid: str, member_mid: str) -> bytes:
    """
    指定した Square メンバーのプロフィール画像を取得する。

    getSquareMember で現在の profile_image_obs_hash を引き、
    公開CDN (profile.line-scdn.net) から直接取得する。
    (get_image とは別エンドポイント/別ドメイン。認証ヘッダは不要)

    Args:
        client: BaseClient インスタンス (bot.client)
        square_mid: 対象 Square の mid (現状 API 呼び出しには不要だが、
            呼び出し側の文脈を明確にするため引数として残している)
        member_mid: 対象メンバーの SquareMemberMid

    Returns:
        画像のバイナリデータ (JPEG/PNG など)
    """
    result = client.square.getSquareMember(squareMemberMid=member_mid)
    member = result.square_member if result else None
    if member is None or not member.profile_image_obs_hash:
        raise ValueError(f"プロフィール画像が見つかりません: member_mid={member_mid}")

    url = f"https://{PROFILE_CDN_DOMAIN}/{member.profile_image_obs_hash}"
    response = httpx.get(url)
    response.raise_for_status()
    return response.content
