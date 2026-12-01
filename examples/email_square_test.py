# -*- coding: utf-8 -*-
"""
LINEPY Example - Email Login -> Joined Square Chats -> Send "bot_test"

Usage:
    python examples/email_square_test.py
    LINE_EMAIL=... LINE_PASSWORD=... python examples/email_square_test.py
    python examples/email_square_test.py --auto  # 保存済みトークンを優先使用
"""

import getpass
import os
import sys
from pathlib import Path
from typing import List

# リポジトリルートを import パスに追加
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from linepy import BaseClient
from linepy.models.generated import SquareChat


def fetch_joined_square_chats(client: BaseClient, page_limit: int = 50) -> List[SquareChat]:
    """参加中の全 SquareChat (メイントーク・サブトーク含む) をページング取得する"""
    chats: List[SquareChat] = []
    continuation_token = None

    while True:
        resp = client.square.getJoinedSquareChats(
            continuationToken=continuation_token,
            limit=page_limit,
        )
        batch = getattr(resp, "chats", None) or []
        chats.extend(batch)
        continuation_token = getattr(resp, "continuation_token", None)
        if not continuation_token or not batch:
            break

    return chats


def fetch_square_names(client: BaseClient, page_limit: int = 50) -> dict[str, str]:
    """SquareChat.name が空のときの補完用に square_mid -> square_name を取得する"""
    names: dict[str, str] = {}
    continuation_token = None

    while True:
        resp = client.square.getJoinedSquares(
            continuationToken=continuation_token,
            limit=page_limit,
        )
        squares = getattr(resp, "squares", None) or []
        for sq in squares:
            if sq.mid and sq.name:
                names[sq.mid] = sq.name
        continuation_token = getattr(resp, "continuation_token", None)
        if not continuation_token or not squares:
            break

    return names


def main() -> None:
    device = os.environ.get("LINE_DEVICE", "DESKTOPWIN")
    storage_path = str(Path(__file__).resolve().parent.parent / ".linepy_storage.json")
    use_auto = "--auto" in sys.argv[1:]

    client = BaseClient(device=device, storage=storage_path)

    try:
        logged_in = False
        if use_auto and client.auto_login():
            logged_in = True

        if not logged_in:
            email = os.environ.get("LINE_EMAIL") or input("Email: ").strip()
            password = os.environ.get("LINE_PASSWORD") or getpass.getpass("Password: ")
            pincode = os.environ.get("LINE_PINCODE", "114514")

            client.login_with_email(
                email=email,
                password=password,
                pincode=pincode,
                e2ee=True,
            )

        display_name = getattr(client.profile, "display_name", "unknown")
        print(f"Logged in as: {display_name} ({client.mid})\n")

        # 参加中 Square チャットを取得
        chats = fetch_joined_square_chats(client)
        if not chats:
            print("参加中の Square チャットが見つかりませんでした。")
            return

        square_names = {}
        if any(not c.name for c in chats):
            square_names = fetch_square_names(client)

        # 連番：トーク名で一覧表示
        for idx, chat in enumerate(chats, start=1):
            talk_name = chat.name or square_names.get(chat.square_mid or "", "(名称なし)")
            print(f"{idx}：{talk_name}")

        # 連番入力
        while True:
            raw = input("\n送信先の連番を入力してください (qで終了): ").strip()
            if raw.lower() == "q":
                print("キャンセルしました。")
                return
            if not raw.isdigit():
                print("数字で入力してください。")
                continue
            num = int(raw)
            if 1 <= num <= len(chats):
                break
            print(f"1〜{len(chats)} の範囲で入力してください。")

        target = chats[num - 1]
        target_name = target.name or square_names.get(target.square_mid or "", "(名称なし)")

        client.square_helper.sendMessage(
            squareChatMid=target.square_chat_mid,
            text="bot_test",
            appendRandomId=False,
        )
        print(f"送信完了 -> {num}：{target_name} ({target.square_chat_mid})")

    finally:
        client.close()


if __name__ == "__main__":
    main()
