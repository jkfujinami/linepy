# -*- coding: utf-8 -*-
"""
Admin module for LINE OC Bot

管理用コマンド（BAN, Kick, Role等）を提供。
"""

import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from line_bot.core.base import BaseModule
from line_bot.core.context import MessageContext
from line_bot.core.storage import Role
from line_bot.helpers.mention import get_square_chat_member_mids, send_all_mention

logger = logging.getLogger("line_bot.admin")

# !restart で一緒に再起動するAIサイドカー(Node/Cascade)の場所。
# main.py はこのプロセスを自分の子として起動していない(ユーザー/agy が
# 別ターミナルで `npx tsx cascade_server.js` を叩いて常駐させている)ため、
# Python側の再起動(os.execv)だけでは一切再起動されない。そのため
# !restart 側で明示的にkill→再起動する。
#   __file__ = .../line_bot/modules/admin.py
#   parents[0]=modules [1]=line_bot
_SIDECAR_DIR = Path(__file__).resolve().parents[1] / "antigravity_sidecar"
_SIDECAR_SCRIPT = "cascade_server.js"


class AdminModule(BaseModule):
    """
    管理モジュール

    Commands:
        !role <MID|mention> <role> - ユーザーの権限を変更 (ADMIN以上)
        !真理眼 [down N] [up N] [all] (リプライして) - リプライ先を中心に未来方向(down)/過去方向(up)へ指定件数分の生イベントをJSONで送信。all指定でメッセージ以外の全イベント種別も対象に含める (ADMIN以上)
        !joined - 参加中の全OCチャットの名前とmidを一覧表示 (OWNER)
        !send <mid> "text" - 指定チャットmidへ直接メッセージを送信 (OWNER)
        !all [メッセージ] - このチャットの全メンバーへメンション(20人ずつ分割送信) (MODERATOR以上)
        !metadata <contentType> '{json}' "text" - 現在のチャットへ任意のcontentMetadataを付けて送信 (OWNER)
        !pid <メンション> - メンション先のメンバーIDを返す
        !unknown start <mid>   - 指定MIDに対するバックグラウンドスレッドを開始 (OWNER)
        !unknown stop [mid]    - バックグラウンドスレッドを停止 (OWNER)
        !invurl [squareChatMid] - 指定チャットMIDから参加用招待リンクを抽出 (OWNER)
        !restart - Botプロセスを再起動する (OWNER)
    """

    name = "admin"
    description = "管理用コマンド"
    priority = 60  # 通常モジュールより少し高め

    def __init__(self, bot):
        super().__init__(bot)
        self._unknown_workers: Dict[str, dict] = {}
        self._unknown_lock = threading.Lock()

    def on_message(self, ctx: MessageContext) -> bool:
        if not ctx.command:
            return False

        cmd = ctx.command.lower()

        # 権限キーベースのディスパッチ (OC / Room / Thread 階層ポリシー対応)
        if cmd == "role":
            if not ctx.require_permission("oc.perm.role"):
                return True
            return self._cmd_role(ctx)
        elif cmd == "broadcast":
            if not ctx.require_permission("admin.broadcast"):
                return True
            return self._cmd_broadcast(ctx)
        elif cmd == "真理眼":
            if not ctx.require_permission("chat.shinrigan"):
                return True
            return self._cmd_shinrigan(ctx)
        elif cmd == "joined":
            if not ctx.require_permission("admin.joined"):
                return True
            return self._cmd_joined(ctx)
        elif cmd == "send":
            if not ctx.require_permission("admin.send"):
                return True
            return self._cmd_send(ctx)
        elif cmd == "all":
            if not ctx.require_permission("chat.all_mention"):
                return True
            return self._cmd_all_mention(ctx)
        elif cmd == "metadata":
            if not ctx.require_permission("admin.metadata"):
                return True
            return self._cmd_metadata(ctx)
        elif cmd == "pid":
            if not ctx.require_permission("chat.pid"):
                return True
            return self._cmd_pid(ctx)
        elif cmd == "unknown":
            if not ctx.require_permission("admin.unknown"):
                return True
            return self._cmd_unknown(ctx)
        elif cmd == "invurl":
            if not ctx.require_permission("admin.invurl"):
                return True
            return self._cmd_invurl(ctx)
        elif cmd == "restart":
            if not ctx.require_permission("admin.restart"):
                return True
            return self._cmd_restart(ctx)
        return False

    def _get_target_mids(self, ctx: MessageContext) -> Optional[str]:
        """引数またはメンションから MID を取得"""
        if ctx.mentions:
            mids = []
            for i in ctx.mentions:
                mids.append(i['M'])
            return mids
        return None
    def _cmd_role(self, ctx: MessageContext) -> bool:
        """!role <MID|mention> <role_name>"""
        args = ctx.command_args.split()
        if len(args) < 2 and (not ctx.mentions or len(args) < 1):
            ctx.reply("⚠️ 使い方: !role <mention> <role_name>\n役職: guest, member, trusted, moderator, admin")
            return True

        target_mids = self._get_target_mids(ctx)
        if not target_mids:
            ctx.reply("⚠️ 対象をメンションで指定してください。\n使い方: !role <@mention> <role_name>")
            return True

        role_name = args[-1].lower()  # 最後の引数を役職名とみなす
        new_role = Role.from_name(role_name)
        if new_role is None:
            ctx.reply(f"❌ 不正な役職名です: {role_name},役職例: guest, member, trusted, moderator, admin")
            return True

        space = ctx.space
        updated = []
        rejected = []
        for mid in target_mids:
            if space is not None:
                ok, reason = space.validate_role_change(
                    actor_mid=ctx.sender_mid,
                    target_mid=mid,
                    new_role=new_role,
                )
                if not ok:
                    rejected.append(f"・{mid[:12]}: {reason}")
                    continue
                space.members.set_role(mid, new_role)
                space.audit.record(
                    actor_mid=ctx.sender_mid,
                    actor_name=ctx.sender_name or ctx.sender_mid[:12],
                    scope_kind="oc",
                    scope_id=str(space.square_mid),
                    action="perm.role",
                    detail=f"target={mid[:12]} role={new_role.short_name}",
                )
            else:
                storage = self.bot.get_square_storage(ctx.square_mid)
                storage.set_role(mid, new_role)
            updated.append(mid)

        lines = []
        if updated:
            lines.append(f"✅ 役職を更新しました: {new_role.display_name}\n💃Target: \n{self._get_names(updated)}")
        if rejected:
            lines.append("❌ 変更拒否:\n" + "\n".join(rejected))
        ctx.reply("\n".join(lines))
        return True


    def _get_names(self, mids: List[str]) -> str:
        """メンバー名一覧を取得"""
        if not mids:
            return "（なし）"

        names = []
        for mid in mids[:30]:
            try:
                m = self.client.square.getSquareMember(squareMemberMid=mid)
                name = m.square_member.display_name
                names.append(f"・{name}")
            except Exception:
                names.append("・???")

        if len(mids) > 30:
            names.append(f"...他{len(mids)-30}人")

        return "\n".join(names)

    def _cmd_broadcast(self, ctx: MessageContext) -> bool:
        """!broadcast <message> - 監視中の全OCにメッセージを送信"""
        message = ctx.command_args
        if not message:
            ctx.reply("⚠️ 使い方: !broadcast <メッセージ>")
            return True

        watched_chats = getattr(self.bot, 'watched_chats', [])
        if not watched_chats:
            ctx.reply("❌ 監視中のチャットがありません。")
            return True

        success_count = 0
        fail_count = 0
        helper = self.bot.client.square_helper
        for chat_mid in watched_chats:
            try:
                # ランダムID付きで送信（BAN回避）
                helper.sendMessage(
                    squareChatMid=chat_mid,
                    text=f"{message}",
                    appendRandomId=True,
                )
                success_count += 1
            except Exception as e:
                logger.warning("Broadcast failed for %s: %s", chat_mid[:12], e)
                fail_count += 1

        ctx.reply(f"✅ 配信完了\n成功: {success_count}\n失敗: {fail_count}")
        return True

    def _cmd_joined(self, ctx: MessageContext) -> bool:
        """!joined - 参加中の全OCチャットの名前とmidを一覧表示"""
        watched_chats = getattr(self.bot, 'watched_chats', [])
        if not watched_chats:
            ctx.reply("❌ 監視中のチャットがありません。")
            return True

        lines = []
        for i, chat_mid in enumerate(watched_chats, start=1):
            try:
                res = self.client.square.getSquareChat(squareChatMid=chat_mid)
                name = res.square_chat.name if res.square_chat else "???"
            except Exception as e:
                logger.warning("getSquareChat failed for %s: %s", chat_mid[:12], e)
                name = "???"
            lines.append(f"{i}. {name}\n   mid: {chat_mid}")

        ctx.reply(f"📋 参加中OC一覧 ({len(watched_chats)}件)\n" + "\n".join(lines))
        return True

    def _cmd_send(self, ctx: MessageContext) -> bool:
        """!send <mid> "text" - 指定チャットmidへ直接メッセージを送信"""
        try:
            args = shlex.split(ctx.command_args)
        except ValueError as e:
            ctx.reply(f"⚠️ 引数の解析に失敗しました: {e}")
            return True

        if len(args) != 2:
            ctx.reply('⚠️ 使い方: !send <mid> "メッセージ"')
            return True

        target_mid, text = args
        try:
            self.client.square_helper.sendMessage(
                squareChatMid=target_mid,
                text=text,
                appendRandomId=True,
            )
            ctx.reply(f"✅ 送信しました: {target_mid[:12]}...")
        except Exception as e:
            ctx.reply(f"❌ 送信に失敗しました: {e}")

        return True

    _JSON_CHUNK_SIZE = 9000  # LINEの1メッセージ上限(9999文字)を踏まえた安全マージン
    _MAX_SHINRIGAN_COUNT = 20  # 大量取得/大量送信の乱用防止用の上限

    _ALL_EVENTS_KEYWORDS = {"all", "全部", "全て", "すべて"}

    def _cmd_shinrigan(self, ctx: MessageContext) -> bool:
        """
        !真理眼 [down N] [up N] [all] (リプライして)
        - リプライ先メッセージを中心に、未来方向(down)・過去方向(up)へ
          それぞれ指定件数分の生イベントをJSONで送信
        - !真理眼               -> リプライ先の1件だけ (メッセージのみ)
        - !真理眼 5              -> リプライ先を含め、そこから5件分(down、後方互換の素の数字指定)
        - !真理眼 down 5         -> 同上 (down を明示指定)
        - !真理眼 up 5           -> リプライ先を含め、そこから過去へ5件分遡る
        - !真理眼 up 3 down 5    -> 過去へ3件 + リプライ先 + 未来へ5件、計9件
        - !真理眼 down 5 all     -> down指定に、メッセージ以外(リアクション通知/既読通知/
                                    メンバー情報更新通知 等)も1件として数えて含める
        """
        if not ctx.reply_message_id:
            ctx.reply(
                "⚠️ 使い方: JSONで見たいメッセージにリプライして !真理眼 [down N] [up N] [all]\n"
                "例: !真理眼 down 5      -> そのメッセージ含め未来へ5件分(メッセージのみ)\n"
                "例: !真理眼 up 3 down 5 -> 過去へ3件 + そのメッセージ + 未来へ5件\n"
                "例: !真理眼 5 all       -> 未来へ5件、リアクション通知等も含めて数える"
            )
            return True

        tokens = ctx.command_args.split()
        count = 1  # down (未来方向、対象含む)
        up_count = 0  # up (過去方向、対象は含まない追加分)
        all_events = False
        i = 0
        while i < len(tokens):
            token = tokens[i]
            low = token.lower()
            if low in self._ALL_EVENTS_KEYWORDS:
                all_events = True
                i += 1
                continue
            if low in ("up", "down"):
                if i + 1 >= len(tokens) or not tokens[i + 1].isdigit():
                    ctx.reply(f"⚠️ {token} の後には数字を指定してください (例: !真理眼 {low} 5)")
                    return True
                value = int(tokens[i + 1])
                if low == "up":
                    up_count = value
                else:
                    count = value
                i += 2
                continue
            if token.isdigit():
                # 後方互換: 素の数字は down 扱い
                count = int(token)
                i += 1
                continue
            ctx.reply(f"⚠️ 不正な引数です: {token}\n使い方: !真理眼 [down N] [up N] [all]")
            return True

        if count < 1:
            ctx.reply("⚠️ down の件数は1以上を指定してください")
            return True
        if up_count < 0:
            ctx.reply("⚠️ up の件数は0以上を指定してください")
            return True
        if count > self._MAX_SHINRIGAN_COUNT or up_count > self._MAX_SHINRIGAN_COUNT:
            ctx.reply(f"⚠️ up/down それぞれ最大{self._MAX_SHINRIGAN_COUNT}までです")
            return True

        results = self.bot.find_message_range(
            ctx.chat_mid, ctx.reply_message_id, count=count, all_events=all_events, up=up_count
        )
        if not results:
            ctx.reply("⚠️ リプライ元のメッセージが見つかりませんでした")
            return True

        json_texts = []
        for info in results:
            raw_event = info.get("raw_event")
            if raw_event is None:
                json_texts.append('{"error": "生イベントは保持されていません(キャッシュ対象外)"}')
                continue
            try:
                # by_alias=False でフィールド名を人間に読める形にする
                # (True だと thrift のフィールド番号のまま出てしまう)
                json_texts.append(raw_event.model_dump_json(by_alias=False, indent=2))
            except Exception as e:
                json_texts.append(f'{{"error": "JSON変換に失敗しました: {e}"}}')

        combined = "\n\n---\n\n".join(json_texts)
        chunks = [
            combined[i:i + self._JSON_CHUNK_SIZE]
            for i in range(0, len(combined), self._JSON_CHUNK_SIZE)
        ] or [""]

        ctx.reply(f"👁️ 真理眼発動 ({len(results)}件 / {len(chunks)}分割)\n{chunks[0]}")
        for chunk in chunks[1:]:
            ctx.send(chunk)
            time.sleep(0.2)

        return True

    _MENTION_CHUNK_SIZE = 20  # 実機検証済み: 21件目からサーバに400で拒否される
    _MAX_ALL_MENTION_MEMBERS = 500  # 25通が上限 (ディスパッチスレッドを長時間塞がないため)

    def _cmd_all_mention(self, ctx: MessageContext) -> bool:
        """!all [メッセージ] - このチャットの全メンバーへメンション(20人ずつ分割送信)"""
        prefix_text = ctx.command_args.strip() or "📢"

        try:
            all_mids = get_square_chat_member_mids(
                self.bot.client,
                ctx.chat_mid,
                max_members=self._MAX_ALL_MENTION_MEMBERS,
            )
        except Exception as e:
            ctx.reply(f"❌ メンバー一覧の取得に失敗しました: {e}")
            return True

        if not all_mids:
            ctx.reply("⚠️ メンバーが取得できませんでした")
            return True

        send_all_mention(
            self.bot.client,
            ctx.chat_mid,
            all_mids,
            prefix_text=prefix_text,
            chunk_size=self._MENTION_CHUNK_SIZE,
        )
        return True

    def _cmd_metadata(self, ctx: MessageContext) -> bool:
        """!metadata <contentType> '{json}' "text" - 現在のチャットへ任意のcontentMetadataを付けて送信"""
        usage = '⚠️ 使い方: !metadata <contentType> \'{"KEY":"VALUE"}\' "text"'
        try:
            args = shlex.split(ctx.command_args)
        except ValueError as e:
            ctx.reply(f"⚠️ 引数の解析に失敗しました: {e}")
            return True

        if len(args) != 3:
            ctx.reply(usage)
            return True

        content_type_str, metadata_str, text = args

        if not content_type_str.isdigit():
            ctx.reply(f"⚠️ contentTypeは数値で指定してください: {content_type_str}")
            return True
        content_type = int(content_type_str)

        try:
            metadata = json.loads(metadata_str)
        except json.JSONDecodeError as e:
            ctx.reply(f"❌ JSONの解析に失敗しました: {e}")
            return True

        if not isinstance(metadata, dict):
            ctx.reply("❌ メタデータはJSONオブジェクト({...})で指定してください。")
            return True

        try:
            self.client.square.sendSquareMessage(
                squareChatMid=ctx.chat_mid,
                text=text,
                contentType=content_type,
                contentMetadata=metadata,
            )
            ctx.reply("✅ 送信しました。")
        except Exception as e:
            ctx.reply(f"❌ 送信に失敗しました: {e}")

        return True

    def _cmd_pid(self, ctx: MessageContext) -> bool:
        """!pid <メンション> - メンション先のメンバーIDを返す"""
        target_mids = self._get_target_mids(ctx)
        if not target_mids:
            ctx.reply("⚠️ 使い方: !pid <メンション>")
            return True

        lines = [f"・{mid}" for mid in target_mids]
        ctx.reply("🆔 メンバーID\n" + "\n".join(lines))
        return True

    def _cmd_unknown(self, ctx: MessageContext) -> bool:
        """
        !unknown start <mid|mention>
        !unknown stop [mid|mention|all]
        !unknown status / list
        """
        args = ctx.command_args.split()
        if not args:
            ctx.reply(
                "⚠️ [unknown] 使い方:\n"
                "・!unknown start <MID|メンション>\n"
                "・!unknown stop [MID|メンション|all]\n"
                "・!unknown status"
            )
            return True

        subcmd = args[0].lower()

        if subcmd == "start":
            target_chat_mid = args[1].strip() if len(args) > 1 else ctx.chat_mid
            if not target_chat_mid:
                ctx.reply("⚠️ 使い方: !unknown start [chat_mid]")
                return True

            with self._unknown_lock:
                worker = self._unknown_workers.get(target_chat_mid)
                if worker and worker["thread"].is_alive():
                    ctx.reply(f"⚠️ チャット {target_chat_mid} のスレッドは既に実行中です。")
                    return True

                stop_event = threading.Event()
                thread = threading.Thread(
                    target=self._unknown_worker_loop,
                    args=(target_chat_mid, stop_event, ctx),
                    daemon=True,
                    name=f"unknown-{target_chat_mid[:8]}",
                )
                self._unknown_workers[target_chat_mid] = {
                    "thread": thread,
                    "stop_event": stop_event,
                    "started_at": time.time(),
                    "chat_mid": target_chat_mid,
                }
                thread.start()

            ctx.reply(f"🚀 [unknown] チャット {target_chat_mid} の処理スレッドを開始しました。")
            return True

        elif subcmd == "stop":
            target_arg = args[1].strip() if len(args) > 1 else None

            with self._unknown_lock:
                alive_workers = {
                    m: w for m, w in self._unknown_workers.items() if w["thread"].is_alive()
                }

                if not alive_workers:
                    ctx.reply("ℹ️ 稼働中の unknown スレッドはありません。")
                    return True

                if target_arg == "all":
                    count = 0
                    for mid, w in alive_workers.items():
                        w["stop_event"].set()
                        count += 1
                    ctx.reply(f"🛑 [unknown] 全てのスレッド ({count}件) に停止シグナルを送信しました。")
                    return True

                target_chat_mid = target_arg or ctx.chat_mid
                worker = alive_workers.get(target_chat_mid)
                if worker:
                    worker["stop_event"].set()
                    ctx.reply(f"🛑 [unknown] チャット {target_chat_mid} のスレッドに停止シグナルを送信しました。")
                    return True

                # 未指定時かつ現在チャットで稼働していない場合、1件のみ稼働中ならそれを停止
                if not target_arg and len(alive_workers) == 1:
                    mid, w = next(iter(alive_workers.items()))
                    w["stop_event"].set()
                    ctx.reply(f"🛑 [unknown] チャット {mid} のスレッドに停止シグナルを送信しました。")
                    return True

                mids_str = "\n".join([f"・{m}" for m in alive_workers.keys()])
                ctx.reply(
                    f"⚠️ 該当するスレッドが見つかりません。対象の chat_mid を指定するか、!unknown stop all を使用してください:\n{mids_str}"
                )
                return True

        elif subcmd in ("status", "list"):
            with self._unknown_lock:
                alive_workers = {
                    m: w for m, w in self._unknown_workers.items() if w["thread"].is_alive()
                }
                if not alive_workers:
                    ctx.reply("ℹ️ 稼働中の unknown スレッドはありません。")
                    return True

                now = time.time()
                lines = [f"📊 [unknown] 稼働中スレッド ({len(alive_workers)}件):"]
                for mid, w in alive_workers.items():
                    uptime = int(now - w["started_at"])
                    lines.append(f"・{mid} (稼働: {uptime}秒)")
                ctx.reply("\n".join(lines))
                return True

        else:
            ctx.reply(
                f"⚠️ 不明なサブコマンドです: {subcmd}\n"
                "使い方:\n"
                "・!unknown start [chat_mid]\n"
                "・!unknown stop [chat_mid|all]\n"
                "・!unknown status"
            )
            return True

    def _unknown_worker_loop(
        self, chat_mid: str, stop_event: threading.Event, ctx: MessageContext
    ) -> None:
        """unknown のバックグラウンドワーカーメインループ"""
        logger.info("[unknown] Worker loop started for chat %s", chat_mid)
        try:
            while not stop_event.is_set():
                self._unknown_worker_step(chat_mid, stop_event, ctx)
                if stop_event.wait(timeout=1.0):
                    break
        except Exception as e:
            logger.exception("[unknown] Worker error for chat %s: %s", chat_mid, e)
        finally:
            with self._unknown_lock:
                self._unknown_workers.pop(chat_mid, None)
            logger.info("[unknown] Worker loop terminated for chat %s", chat_mid)

    def _unknown_worker_step(
        self, chat_mid: str, stop_event: threading.Event, ctx: MessageContext
    ) -> None:
        """
        unknown の周期タスク処理基盤。
        将来の具体的なロジックをここに実装する。
        """
        prefix_text = ctx.command_args.strip() or "📢"

        try:
            all_mids = get_square_chat_member_mids(
                self.bot.client,
                chat_mid,
                max_members=self._MAX_ALL_MENTION_MEMBERS,
            )
        except Exception as e:
            ctx.reply(f"❌ メンバー一覧の取得に失敗しました: {e}")
            return True

        if not all_mids:
            ctx.reply("⚠️ メンバーが取得できませんでした")
            return True

        send_all_mention(
            self.bot.client,
            chat_mid,
            all_mids,
            prefix_text=prefix_text,
            chunk_size=self._MENTION_CHUNK_SIZE,
            delay=0.5,
        )

        return True

    def _restart_cascade_sidecar(self) -> None:
        """
        AIサイドカー(cascade_server.js)をkillして新しいプロセスで起動し直す。

        main.py の子プロセスではなく独立して常駐させている運用のため、
        Python側のos.execvだけでは再起動されない。os.execv に置き換わる
        「前」にここを呼ぶ必要がある(置き換わった後はこの関数ごと消える)。
        """
        try:
            subprocess.run(
                ["pkill", "-f", _SIDECAR_SCRIPT],
                check=False,
                capture_output=True,
            )
            logger.info("[restart] Sent kill to existing %s", _SIDECAR_SCRIPT)
        except Exception as e:
            logger.warning("[restart] Failed to kill existing sidecar (continuing): %s", e)

        time.sleep(1.0)  # ポート解放待ち

        try:
            log_path = _SIDECAR_DIR / "cascade_server.log"
            with open(log_path, "a") as log_file:
                subprocess.Popen(
                    ["npx", "tsx", _SIDECAR_SCRIPT],
                    cwd=str(_SIDECAR_DIR),
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # Pythonプロセスの再起動/終了に巻き込まれず独立して生き残る
                    env=os.environ.copy(),
                )
            logger.info("[restart] Relaunched %s (log: %s)", _SIDECAR_SCRIPT, log_path)
        except Exception as e:
            logger.warning("[restart] Failed to relaunch sidecar: %s", e)

    def _cmd_invurl(self, ctx: MessageContext) -> bool:
        """
        !invurl [squareChatMid] - 指定したチャットMIDの参加用招待リンクを抽出 (OWNER)
        """
        args = ctx.args
        chat_mid = args[0] if args else ctx.chat_mid

        if not chat_mid:
            ctx.reply("⚠️ チャットMIDが指定されていません。")
            return True

        try:
            chat_res = self.bot.client.square.getSquareChat(chat_mid)
            square_chat = getattr(chat_res, "square_chat", None)
            square_mid = getattr(square_chat, "square_mid", None) if square_chat else None

            if not square_mid:
                ctx.reply(f"❌ 該当チャットからスクエアMIDを特定できませんでした: {chat_mid}")
                return True

            ticket_res = self.bot.client.square.getSquareInvitationTicketUrl(square_mid)
            invitation_url = getattr(ticket_res, "invitation_url", None)

            if invitation_url:
                ctx.reply(f"🔗 招待リンク:\n{invitation_url}")
            else:
                ctx.reply("❌ 招待リンクの取得に失敗しました。")
        except Exception as e:
            logger.exception("[admin] invurl error: %s", e)
            ctx.reply(f"❌ エラーが発生しました: {e}")

        return True

    def _cmd_restart(self, ctx: MessageContext) -> bool:
        """
        !restart - BotプロセスとAIサイドカーを再起動する (OWNER)

        1. AIサイドカー(cascade_server.js)をkillして起動し直す
        2. os.execv で現在のPythonプロセスを同じコマンドラインで丸ごと
           置き換える(PIDは変わらない)
        コード修正を反映させたい時用。返信を実際に送り終えてから実行したい
        ので、即座にではなく少し遅らせる。
        """
        ctx.reply("🔄 本体とAIサーバーを再起動するね、少し待ってて...")

        def _do_restart():
            self._restart_cascade_sidecar()
            logger.info("Restarting process via os.execv: %s", sys.argv)
            os.execv(sys.executable, [sys.executable] + sys.argv)

        threading.Timer(1.5, _do_restart).start()
        return True

