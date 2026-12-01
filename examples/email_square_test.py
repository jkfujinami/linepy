# -*- coding: utf-8 -*-
"""
LINEPY Example - Email Login -> Search Joined Square Chats -> Send "bot_test"

Usage:
    python examples/email_square_test.py               # 保存済みトークンを優先再利用 (なければ Email ログイン)
    python examples/email_square_test.py --force-login # 保存済みトークンを無視して Email ログイン
    LINE_EMAIL=... LINE_PASSWORD=... python examples/email_square_test.py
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


def fetch_joined_square_chats(client: BaseClient, page_limit: int = 200) -> List[SquareChat]:
    """参加中の全 SquareChat (メイントーク・サブトーク含む) を取得する.

    Note:
        LINE サーバは getJoinedSquareChats に対して 501 (NO XLT:Not yet implemented) を
        返すため、linejs と同様に fetchMyEvents の初回同期から取得する。
    """
    return client.square_helper.get_joined_square_chats(limit=page_limit)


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
    force_login = "--force-login" in sys.argv[1:]

    client = BaseClient(device=device, storage=storage_path)

    try:
        logged_in = False
        if not force_login and client.auto_login():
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

        entries = [
            (chat, chat.name or square_names.get(chat.square_mid or "", "(名称なし)"))
            for chat in chats
        ]
        print(f"参加中の Square チャット: {len(entries)} 件 (一覧は表示せず検索します)")

        # 検索 -> 連番表示 -> 選択
        target = None
        target_name = ""
        selected_num = 0

        while target is None:
            query = input("\n検索するトーク名を入力してください (部分一致 / qで終了): ").strip()
            if query.lower() == "q":
                print("キャンセルしました。")
                return
            if not query:
                print("検索ワードを入力してください。")
                continue

            needle = query.casefold()
            matches = [
                (chat, talk_name)
                for chat, talk_name in entries
                if needle in talk_name.casefold()
                or needle in square_names.get(chat.square_mid or "", "").casefold()
            ]
            if not matches:
                print(f"「{query}」に一致するトークが見つかりませんでした。")
                continue

            print(f"\n検索結果: {len(matches)} 件")
            for idx, (_, talk_name) in enumerate(matches, start=1):
                print(f"{idx}：{talk_name}")

            while True:
                raw = input("\n送信先の連番を入力してください (rで再検索 / qで終了): ").strip()
                if raw.lower() == "q":
                    print("キャンセルしました。")
                    return
                if raw.lower() == "r":
                    break
                if not raw.isdigit():
                    print("数字で入力してください。")
                    continue
                num = int(raw)
                if 1 <= num <= len(matches):
                    selected_num = num
                    target, target_name = matches[num - 1]
                    break
                print(f"1〜{len(matches)} の範囲で入力してください。")

        client.square_helper.sendMessage(
            squareChatMid=target.square_chat_mid,
            text="bot_test",
            appendRandomId=False,
        )
        print(f"送信完了 -> {selected_num}：{target_name} ({target.square_chat_mid})")

    finally:
        client.close()


if __name__ == "__main__":
    main()
