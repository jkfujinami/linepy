# -*- coding: utf-8 -*-
"""
Help module for LINE OC Bot

全モジュールのコマンドヘルプを一元管理する。
各モジュールが自分のdocstringに書いているコマンド一覧とは別に、
ここでジャンル単位の要約/詳細をまとめて管理し、!helpから引けるようにする。

    !help          - ジャンル一覧(概要)を表示
    !help <ジャンル> - 指定ジャンルの詳細コマンド一覧を表示

オーナー限定コマンドも含めて全ジャンルを表示する(このBotは身内運用前提のため、
コマンドの存在自体を隠す必要はない。実際の実行可否は各モジュール側の
has_permission()チェックで別途ガードされる)。
"""

from typing import Dict, Iterable, NamedTuple, Tuple

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext


class _Category(NamedTuple):
    summary: str   # !help (引数なし) に出す一行要約
    detail: str    # !help <ジャンル> に出す詳細
    aliases: Tuple[str, ...] = ()


_CATEGORIES: Dict[str, _Category] = {
    "oc": _Category(
        summary="OC / トーク / スレッド単位の動的権限・設定管理 (!oc / !perm / !cfg)",
        detail=(
            "⚙️ OC独立コンテナ管理 (Global > OC > トーク > スレッド)\n"
            "!oc status - OC・トーク・スレッドのステータス確認\n"
            "!oc tree - 入れ子構造と各階層のカスタム設定数一覧\n"
            "!oc sync - LINE管理者/副官をこのOCのMODERATORへ同期\n"
            "!oc preset <strict|normal|relaxed> - 運用プリセット一括適用\n"
            "!oc audit [件数] - 権限・設定変更の監査ログ\n"
            "\n"
            "【権限の動的操作 (!perm)】\n"
            "!perm show [@メンション] - 実効権限と上書き確認\n"
            "!perm keys - 全権限キー一覧\n"
            "!perm role @メンション <role> - 基本ロール変更\n"
            "!perm [oc|room|thread] allow/deny @メンション <key> - 個別許可/拒否\n"
            "!perm [oc|room|thread] clear @メンション [key] - 個別上書き解除\n"
            "!perm [oc|room|thread] grant/revoke <role> <key> - ロール権限束編集\n"
            "\n"
            "【設定の動的操作 (!cfg)】\n"
            "!cfg [カテゴリ] - 有効設定値と適用階層を確認\n"
            "!cfg set <key> <val> / !cfg room <key> <val> / !cfg thread <key> <val>\n"
            "!cfg [oc|room|thread] unset <key> - 上書きを解除して親へ戻す\n"
            "!cfg [oc|room|thread] feature <name> <on|off> - 機能ON/OFF\n"
            "!cfg keys - 設定キー仕様と型ヒント一覧\n"
            "\n"
            "【オーナー専用・全OC横断 / リモート操作】\n"
            "!oc list - 管理中の全OC一覧 (短縮ID表示)\n"
            "!oc all preset <strict|normal|relaxed> - 全OCへプリセット一括適用\n"
            "!cfg global <key> <val> - 全OCの既定値を変更 (個別上書きは維持)\n"
            "!cfg all <key> <val> / !cfg all feature <name> <on|off> - 全OC/トーク/スレッドへ強制統一\n"
            "!perm all grant/revoke <role> <key> / !perm all reset - 全OC横断でロール権限を統一\n"
            "!cfg target <ID> ... / !perm target <ID> ... / !oc target <ID> ... - 別OC/トーク/スレッドをリモート編集 (@ID も可)"
        ),
        aliases=("oc", "perm", "perms", "permission", "cfg", "config", "setting", "settings"),
    ),
    "protect": _Category(
        summary="荒らし対策・ミュート管理",
        detail=(
            "🛡️ 保護モジュール (副官権限付与の必要あり)\n"
            "!protect - 保護ステータス・ミュート人数の確認\n"
            "!mute <@メンション|MID> - ユーザーをミュート (MODERATOR以上)\n"
            "!unmute <@メンション|MID> - ミュート解除 (MODERATOR以上)\n"
            "!mutelist - 現在ミュート中のユーザー一覧 (MODERATOR以上)\n"
            "※ `!protect mute ...` の形式でも実行可能です"
        ),
        aliases=("protect", "保護", "mute", "unmute", "mutelist", "banlist"),
    ),
    "admin": _Category(
        summary="権限変更/一斉送信などの運営コマンド",
        detail=(
            "🛠️ 管理コマンド\n"
            "!role <mention> <role名> - 権限変更 (MODERATOR以上)\n"
            "!setrole <MID> <role> - 権限変更 (ADMIN以上)\n"
            "!broadcast <message> - 監視中の全OCに一斉送信 (ADMIN以上)\n"
            "!all [message] - このチャットの全員にメンション (MODERATOR以上)\n"
            "!真理眼 [down N] [up N] [all] (リプライして) - 生イベントをJSONで表示 (ADMIN以上)\n"
            "!joined - 参加中OCの名前とmid一覧 (OWNER)\n"
            "!send <mid> \"text\" - 任意チャットへ直接メッセージ送信 (OWNER)\n"
            "!metadata <contentType> '{json}' \"text\" - 任意contentMetadata付きで送信 (OWNER)\n"
            "!invurl [squareChatMid] - 参加用招待リンクを抽出 (OWNER)\n"
            "!restart - Botプロセスを再起動 (OWNER)\n"
            "!pid <mention> - メンション先のメンバーIDを表示 (権限不問)\n"
            "役職一覧: banned, guest, member, trusted, moderator, admin"
        ),
        aliases=("admin", "role", "broadcast", "setrole", "joined", "send", "restart"),
    ),
    "rp": _Category(
        summary="既読状況の追跡・確認",
        detail=(
            "📖 既読チェッカー (rp)\n"
            "!rp set - チェックポイントを設置\n"
            "!rp check - 最新メッセージの既読者を表示\n"
            "!rp list - チェックポイント以降の既読者を表示\n"
            "!rp bad - 既読したが発言していないメンバーを表示\n"
            "!rp reset - 既読追跡をリセット\n"
            "※ 詳細は `!rp` とだけ送ってもヘルプが出ます"
        ),
        aliases=("rp",),
    ),
    "luka": _Category(
        summary="AIキャラクター「ルカちゃん」と会話・各種操作依頼",
        detail=(
            "🤍 ルカちゃん (luka)\n"
            "!ルカ <message> / !luka <message> - 会話する (!ルカ2 も可)\n"
            "!lukareset / !ルカリセット - このチャットの会話記憶を初期化\n"
            "!lukamode [main|thread|auto on/off] - 会話先や自動介入の切り替え (ADMIN以上)\n"
            "・AntigravityのCascadeセッションでチャットごとの独立した長期記憶を保持\n"
            "・ボット自身へのメンションやリプライでも反応します\n"
            "・「〜のイラスト描いて」と頼むとAI画像生成して送信\n"
            "・Web検索や情報取得ツールを安全に利用可能\n"
            "\n"
            "【ルカに会話で依頼できる操作】\n"
            "・!syncmod (役職同期): 「副官に権限付けて」等でLINE副官をMODERATORに同期\n"
            "・!make (カード生成): 「○○ってカード作って」で名言カードを作成\n"
            "・!rp (既読確認): 「既読確認して」で既読者リストをチェック\n"
            "・!join / !update / !pending: OCへの参加や待機中チェック"
        ),
        aliases=("luka", "ルカ", "lukamode", "lukav2", "ルカ2", "luka2", "lukareset", "ルカリセット", "lukamode2", "syncmod"),
    ),
    "join": _Category(
        summary="OCへの参加申請・参加待ちの管理",
        detail=(
            "✅ OC参加機能\n"
            "!join <ticket> [displayName] [code] - 招待チケットから参加申請 (<>必須 []任意)\n"
            "!update - 参加待機中のOCをチェックして入室済みなら監視対象に追加\n"
            "!pending - 参加待機中リストを表示"
        ),
        aliases=("join", "update", "pending"),
    ),
    "common": _Category(
        summary="雑多な汎用コマンド (ping/make/チケット抽出など)",
        detail=(
            "🖼️ 汎用コマンド\n"
            "!ping - 疎通確認\n"
            "!hello - 挨拶を返す\n"
            "!make <text> - 自分の名前・アイコンでカード画像を生成\n"
            "!make (メッセージにリプライして) - リプライ先の投稿者・本文でカード画像を生成\n"
            "!ticket <招待URLを含む文章> - 貼り付けた文章から招待チケットだけ抽出 (!tiket も可)\n"
            "!thread (メッセージにリプライして) - そのスレッドの監視を開始\n"
            "(これをしないとスレッド内の発言にBotは気づけません)"
        ),
        aliases=("common", "make", "ping", "ticket", "tiket", "thread", "hello"),
    ),
    "test": _Category(
        summary="自分の情報確認・動作確認用コマンド",
        detail=(
            "🔧 テスト/本人情報\n"
            "!test - 動作確認と自分の権限表示\n"
            "!myid - 自分のMIDを表示\n"
            "!stats - 自分の発言統計を表示"
        ),
        aliases=("test", "myid", "stats"),
    ),
}

# !help (引数なし) に表示する順番
_ORDER = ["oc", "protect", "admin", "rp", "luka", "join", "common", "test"]

_ALIASES: Dict[str, str] = {
    alias: key for key, cat in _CATEGORIES.items() for alias in cat.aliases
}


def get_all_commands_text() -> str:
    """
    全ジャンルのコマンド詳細を1つのテキストにまとめて返す。

    他モジュールからBotの使い方説明に流用するための公開関数
    (例: ルカちゃん(modules/luka.py)が「Botの使い方」を聞かれたときの
    応答コンテキストに利用する)。
    """
    return "\n\n".join(_CATEGORIES[key].detail for key in _ORDER)


def get_commands_text(exclude: Iterable[str] = ()) -> str:
    """get_all_commands_text() の、指定ジャンルを除外できる版。

    一部の外部AIバックエンド(例: Antigravity/Gemini経由)に、mute/BAN/
    一斉送信のような管理コマンドの説明文をそのまま渡すと、プロンプト側の
    安全フィルタに引っかかって拒否されるケースを確認している。そのため
    ルカちゃん(modules/luka.py)はこちらを使い、"admin" ジャンルを除外して
    渡す(管理コマンドの詳細はオーナーが直接 `!help admin` で見れば良く、
    AIに丸ごと読ませる必要はないため)。
    """
    return "\n\n".join(
        _CATEGORIES[key].detail for key in _ORDER if key not in exclude
    )


class HelpModule(BaseModule):
    """
    ヘルプモジュール

    Commands:
        !help - ジャンル一覧(概要)を表示
        !help <ジャンル> - 指定ジャンルの詳細コマンド一覧を表示
    """

    name = "help"
    description = "コマンドヘルプの一元表示"

    def on_message(self, ctx: MessageContext) -> bool:
        if ctx.command != "help":
            return False
        return self._cmd_help(ctx)

    def _cmd_help(self, ctx: MessageContext) -> bool:
        arg = ctx.command_args.strip().lower()

        if not arg:
            lines = [
                "📚 コマンド一覧(ジャンル)",
                "詳しくは `!help <ジャンル>` で確認してください (例: !help rp)",
                "",
            ]
            for key in _ORDER:
                lines.append(f"・!help {key} - {_CATEGORIES[key].summary}")
            lines.append("")
            lines.append("※ !rp は引数なしで送るだけでも詳細ヘルプが出ます")
            ctx.reply("\n".join(lines))
            return True

        key = _ALIASES.get(arg, arg)
        category = _CATEGORIES.get(key)
        if not category:
            ctx.reply(f"⚠️ 不明なジャンルです: {arg}\n!help で一覧を確認してください")
            return True

        ctx.reply(category.detail)
        return True
