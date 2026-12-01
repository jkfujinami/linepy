# -*- coding: utf-8 -*-
"""
LINE OC Bot - メインエントリーポイント

Usage:
    python main.py
"""

import logging
import sys
import time
from pathlib import Path

# linepy をインポートできるようにパスを追加
sys.path.insert(0, str(Path(__file__).parent.parent))

from line_bot.core import Bot
from line_bot.core.watch_storage import WatchStorage
from line_bot.modules import (
    AdminModule,
    BanHandlerModule,
    CommonModule,
    HelpModule,
    JoinModule,
    LukaModule,
    OCControlModule,
    RateLimiterModule,
    ReadCheckerModule,
    RoleSyncModule,
    TestModule,
    JoinReplayModule,
    ProtectionModule
)

from linepy import BaseClient

# ログ設定（DEBUGで詳細ログ、INFOで通常）
logging.basicConfig(
    level=logging.DEBUG ,  # 開発中はDEBUG、本番はINFOに変更
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
# httpx 関連のログは多すぎるので抑制
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("hpack").setLevel(logging.WARNING)
logger = logging.getLogger("line_bot")


# ========== 設定 ==========

# 監視するチャットのチケット
CHAT_TICKETS = [
    "zQ-Nyjb00GBp2JYDcnkbCBxhpj6_gS22UhgwKw",  # ここを変更
    "k4lVsdpv0sITMg0Ws15AoAsCTM65FKJJKGwgnw?"
]

# グローバル管理者（MID）
GLOBAL_ADMINS = [
    "p6df434ef8f1468d99f48731dc7ff3af3"
    # "p1234...",  # 管理者のMIDを追加
]


def main():
    # クライアント初期化
    # tools/device/extract_primary_token.py が書き出す実機トークン
    # (repo ルート直下の .linepy_storage.json)。CWDに依存しないよう
    # main.py 自身の場所から解決する。
    client = BaseClient(
        device="ANDROID",
        storage=str(Path(__file__).resolve().parent.parent / ".linepy_storage.json"),
    )

    # ログイン
    if not client.auto_login():
        print("❌ Auto-login failed. Starting QR login...")
        client.login_with_qr()

    print(f"✅ Logged in as: {client.profile.display_name}")

    # Bot 初期化
    bot = Bot(client, data_dir=Path("data"))

    # グローバル管理者を設定
    for admin_mid in GLOBAL_ADMINS:
        bot.global_storage.add_global_admin(admin_mid)

    # モジュール登録
    bot.register(BanHandlerModule)
    bot.register(RateLimiterModule)
    bot.register(ProtectionModule)
    bot.register(OCControlModule)
    bot.register(AdminModule)
    bot.register(CommonModule)
    bot.register(HelpModule)
    bot.register(LukaModule)
    bot.register(TestModule)
    bot.register(ReadCheckerModule)
    bot.register(JoinModule)
    bot.register(RoleSyncModule)
    bot.register(JoinReplayModule)

    # チャットMIDを取得
    chat_mids = []
    helper = client.square_helper

    for ticket in CHAT_TICKETS:
        try:
            mid = helper.getSquareChatMidbyInvitationTicket(ticket)
            chat_mids.append(mid)
            print(f"📌 Watching: {mid[:16]}... (Ticket: {ticket[:10]}...)")
        except Exception as e:
            print(f"⚠️ Could not get MID for ticket {ticket[:10]}...: {e}")

    # ストレージから保存済みチャットを読み込んでマージ
    watch_storage = WatchStorage()
    stored_chats = watch_storage.get_watched()
    for mid in stored_chats:
        if mid not in chat_mids:
            chat_mids.append(mid)
            print(f"📌 Watching (stored): {mid[:16]}...")

    if not chat_mids:
        print("❌ No chats to watch. Exiting.")
        return
    # 開始
    print(f"\n🚀 Starting bot with {len(chat_mids)} chat(s)...")
    print("Commands: !test, !myid, !stats")
    print("Press Ctrl+C to stop.\n")

    bot.start(chat_mids, fetch_type=2, receive_all_events=True)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 Stopping bot...")
        bot.stop()
        print("👋 Bye!")


if __name__ == "__main__":
    main()
