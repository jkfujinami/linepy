# -*- coding: utf-8 -*-
"""
Unit & Integration Tests for Nested OpenChat OOP Architecture:
    Global -> OpenChatSpace (SquareMid) -> ChatRoom (ChatMid) -> ChatThread (ThreadMid)
    + Dynamic LINE chat commands (!oc / !perm / !cfg)
    + Runtime integration (BanHandler, RateLimiter, Protection, Common, JoinReplay)
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from line_bot.core.bot import Bot
from line_bot.core.context import JoinContext, MessageContext
from line_bot.domain.ids import ChatMid, InvalidMidError, MemberMid, ScopeKind, SquareMid, ThreadMid
from line_bot.domain.policy import Role
from line_bot.domain.settings import SettingValidationError
from line_bot.infra.repository import GlobalRepository, OpenChatRepository
from line_bot.modules.ban_handler import BanHandlerModule
from line_bot.modules.common import CommonModule
from line_bot.modules.join_replay import JoinReplayModule
from line_bot.modules.oc_control import OCControlModule
from line_bot.modules.protection import ProtectionModule
from line_bot.modules.rate_limiter import RateLimiterModule


class TestTypedIds(unittest.TestCase):
    def test_valid_and_invalid_mids(self):
        self.assertEqual(SquareMid("s0001"), "s0001")
        self.assertEqual(ChatMid("m0001"), "m0001")
        self.assertEqual(ThreadMid("t0001"), "t0001")
        self.assertEqual(MemberMid("p0001"), "p0001")
        self.assertEqual(MemberMid("u0001"), "u0001")

        # 取り違えを構造的に拒否すること
        with self.assertRaises(InvalidMidError):
            SquareMid("m12345")
        with self.assertRaises(InvalidMidError):
            ChatMid("s12345")
        with self.assertRaises(InvalidMidError):
            ThreadMid("m12345")
        with self.assertRaises(InvalidMidError):
            MemberMid("s12345")


class TestNestedScopeInheritance(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="linebot_test_"))
        self.global_repo = GlobalRepository(self.tmp)
        self.oc_repo = OpenChatRepository(self.tmp, self.global_repo.scope)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_four_level_settings_cascade_and_isolation(self):
        oc_a = self.oc_repo.get_space("s_oc_a")
        oc_b = self.oc_repo.get_space("s_oc_b")

        main_room = oc_a.get_room("m_main")
        sub_room = oc_a.get_room("m_sub")
        thread_1 = sub_room.get_thread("t_1")
        thread_2 = sub_room.get_thread("t_2")

        # 初期値は Global default
        res = thread_1.resolve_setting("rate.max_commands")
        self.assertEqual(res.value, 3)
        self.assertEqual(res.source_scope, ScopeKind.GLOBAL)

        # OC-A だけ変更 -> OC-B には影響しない
        oc_a.set_setting("rate.max_commands", 10)
        self.assertEqual(thread_1.get_setting("rate.max_commands"), 10)
        self.assertEqual(oc_b.get_setting("rate.max_commands"), 3)

        # サブトークだけ上書き -> メイントークには影響しない
        sub_room.set_setting("rate.max_commands", 5)
        self.assertEqual(main_room.get_setting("rate.max_commands"), 10)
        self.assertEqual(sub_room.get_setting("rate.max_commands"), 5)
        self.assertEqual(thread_1.get_setting("rate.max_commands"), 5)

        # スレッド1だけ上書き -> スレッド2には影響しない
        thread_1.set_setting("rate.max_commands", 1)
        r1 = thread_1.resolve_setting("rate.max_commands")
        r2 = thread_2.resolve_setting("rate.max_commands")
        self.assertEqual((r1.value, r1.source_scope), (1, ScopeKind.THREAD))
        self.assertEqual((r2.value, r2.source_scope), (5, ScopeKind.ROOM))

        # unset で親階層 (Room) へフォールバック
        thread_1.unset_setting("rate.max_commands")
        r1_after = thread_1.resolve_setting("rate.max_commands")
        self.assertEqual((r1_after.value, r1_after.source_scope), (5, ScopeKind.ROOM))

        # 型バリデーション
        with self.assertRaises(SettingValidationError):
            oc_a.set_setting("rate.max_commands", "not_an_int")
        with self.assertRaises(SettingValidationError):
            oc_a.set_setting("rate.max_commands", 0)  # min_value=1

    def test_four_level_permissions_and_feature_cascade(self):
        oc = self.oc_repo.get_space("s_oc_1")
        main_room = oc.get_room("m_main")
        sub_room = oc.get_room("m_sub")
        event_thread = sub_room.get_thread("t_event")

        alice = "p_alice_000000000000000000000001"
        bob = "p_bob_00000000000000000000000002"
        oc.members.set_role(alice, Role.MEMBER)
        oc.members.set_role(bob, Role.MODERATOR)

        # 既定: MEMBER は chat.all_mention 不可、MODERATOR は可
        self.assertFalse(main_room.authorize(alice, "chat.all_mention").allowed)
        self.assertTrue(main_room.authorize(bob, "chat.all_mention").allowed)

        # OCレベルで MODERATOR から chat.all_mention を剥奪
        oc.policy.revoke_role(Role.MODERATOR, "chat.all_mention")
        self.assertFalse(main_room.authorize(bob, "chat.all_mention").allowed)

        # サブトークだけ MODERATOR に再付与
        sub_room.policy.grant_role(Role.MODERATOR, "chat.all_mention")
        self.assertFalse(main_room.authorize(bob, "chat.all_mention").allowed)
        self.assertTrue(sub_room.authorize(bob, "chat.all_mention").allowed)

        # スレッド内だけ Alice (MEMBER) にピンポイント許可
        event_thread.policy.allow_user(alice, "chat.all_mention")
        self.assertFalse(sub_room.authorize(alice, "chat.all_mention").allowed)
        self.assertTrue(event_thread.authorize(alice, "chat.all_mention").allowed)

        # 機能トグルの入れ子: OCで luka OFF -> sub_room で ON -> event_thread で OFF
        oc.set_setting("feature.luka", False)
        sub_room.set_setting("feature.luka", True)
        event_thread.set_setting("feature.luka", False)

        self.assertFalse(main_room.authorize(alice, "luka.chat").allowed)
        self.assertTrue(sub_room.authorize(alice, "luka.chat").allowed)
        self.assertFalse(event_thread.authorize(alice, "luka.chat").allowed)

    def test_security_guards_prevent_escalation_and_lockout(self):
        oc = self.oc_repo.get_space("s_oc_sec")
        mod = "p_mod_00000000000000000000000001"
        admin = "p_adm_00000000000000000000000002"
        member = "p_mem_00000000000000000000000003"
        oc.members.set_role(mod, Role.MODERATOR)
        oc.members.set_role(admin, Role.ADMIN)
        oc.members.set_role(member, Role.MEMBER)

        # 1. MODERATOR は自分が持たない admin.broadcast を他者へ付与不可
        ok, _ = oc.validate_permission_mutation(
            actor_mid=mod, perm_pattern="admin.broadcast", target_mid=member, is_grant_or_allow=True
        )
        self.assertFalse(ok)

        # 2. ADMIN でもオーナー専用権限 (admin.restart) は付与不可
        ok, _ = oc.validate_permission_mutation(
            actor_mid=admin, perm_pattern="admin.restart", target_mid=member, is_grant_or_allow=True
        )
        self.assertFalse(ok)

        # 3. 自己ロックアウト防止: ADMIN が自分自身から oc.perm.manage を剥奪不可
        ok, _ = oc.validate_permission_mutation(
            actor_mid=admin, perm_pattern="oc.perm.manage", target_mid=admin, is_grant_or_allow=False
        )
        self.assertFalse(ok)

        # 4. 上位者保護: MODERATOR は ADMIN のロールを変更不可
        ok, _ = oc.validate_role_change(actor_mid=mod, target_mid=admin, new_role=Role.BANNED)
        self.assertFalse(ok)

    def test_persistence_and_legacy_migration(self):
        # レガシー v1 square ファイルと旧 luka.py が誤保存した squares/m*.json を配置
        squares_dir = self.tmp / "squares"
        squares_dir.mkdir(parents=True, exist_ok=True)
        (squares_dir / "s_legacy_01.json").write_text(
            json.dumps(
                {
                    "square_mid": "s_legacy_01",
                    "settings": {},
                    "users": {
                        "p_old_mod": {"role": 80, "display_name": "OldMod", "message_count": 42}
                    },
                }
            ),
            encoding="utf-8",
        )
        (squares_dir / "m_legacy_room.json").write_text(
            json.dumps(
                {
                    "square_mid": "m_legacy_room",
                    "settings": {"luka_mode": "thread", "luka_auto_intervene": False},
                    "users": {},
                }
            ),
            encoding="utf-8",
        )

        # ロードして自動移行を確認
        space = self.oc_repo.get_space("s_legacy_01")
        self.assertEqual(space.members.get_role("p_old_mod"), Role.MODERATOR)
        self.assertEqual(space.members.get("p_old_mod").message_count, 42)

        room = self.oc_repo.get_room("s_legacy_01", "m_legacy_room")
        self.assertEqual(room.get_setting("luka.mode"), "thread")
        self.assertFalse(room.get_setting("luka.auto_intervene"))

        # スレッド設定を追加して再ロード
        th = room.get_thread("t_nested_01")
        th.set_setting("luka.auto_intervene", True)
        th.policy.allow_user("p_special", "chat.all_mention")

        # 別インスタンスのリポジトリから読み直して完全復元を検証
        repo2 = OpenChatRepository(self.tmp, self.global_repo.scope)
        reloaded_space = repo2.get_space("s_legacy_01")
        reloaded_room = reloaded_space.get_room("m_legacy_room")
        reloaded_th = reloaded_room.get_thread("t_nested_01")

        self.assertEqual(reloaded_room.get_setting("luka.mode"), "thread")
        self.assertFalse(reloaded_room.get_setting("luka.auto_intervene"))
        self.assertTrue(reloaded_th.get_setting("luka.auto_intervene"))
        self.assertTrue(reloaded_th.authorize("p_special", "chat.all_mention").allowed)
        self.assertFalse(reloaded_room.authorize("p_special", "chat.all_mention").allowed)


class TestDynamicChatCommandsAndIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="linebot_cmd_"))
        self.client = MagicMock()
        self.client.square_helper = MagicMock()
        self.client.square = MagicMock()
        self.client.square.getSquareMember.return_value = MagicMock(
            square_member=MagicMock(display_name="TargetUser")
        )

        self.bot = Bot(self.client, data_dir=self.tmp)
        self.owner_mid = "p00000000000000000000000000000001"
        self.admin_mid = "p00000000000000000000000000000002"
        self.mod_mid = "p00000000000000000000000000000003"
        self.member_mid = "p00000000000000000000000000000004"

        self.bot.global_storage.add_global_admin(self.owner_mid)

        self.space = self.bot.get_space("s_test_oc")
        self.space.members.set_role(self.admin_mid, Role.ADMIN)
        self.space.members.set_role(self.mod_mid, Role.MODERATOR)
        self.space.members.set_role(self.member_mid, Role.MEMBER)

        self.bot.register(BanHandlerModule)
        self.bot.register(RateLimiterModule)
        self.bot.register(ProtectionModule)
        self.bot.register(OCControlModule)
        self.bot.register(CommonModule)
        self.bot.register(JoinReplayModule)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dispatch(
        self,
        text: str,
        *,
        sender_mid: str,
        square_mid: str = "s_test_oc",
        chat_mid: str = "m_main",
        thread_mid: str | None = None,
        mentions=None,
    ) -> str:
        self.client.square_helper.sendMessage.reset_mock()
        self.client.square_helper.sendThreadMessage.reset_mock()

        space = self.bot.get_space(square_mid)
        room = self.bot.get_room(square_mid, chat_mid)
        thread = room.get_thread(thread_mid) if thread_mid else None

        ctx = MessageContext(
            bot=self.bot,
            chat_mid=chat_mid,
            square_mid=square_mid,
            sender_mid=sender_mid,
            sender_name="Tester",
            message_id="msg_1",
            text=text,
            mentions=mentions or [],
            thread_mid=thread_mid,
            _space=space,
            _room=room,
            _thread=thread,
        )
        for mod in self.bot.modules:
            if mod.on_message(ctx):
                break

        if thread_mid and self.client.square_helper.sendThreadMessage.called:
            return self.client.square_helper.sendThreadMessage.call_args[1]["text"]
        if self.client.square_helper.sendMessage.called:
            return self.client.square_helper.sendMessage.call_args[1]["text"]
        return ""

    def test_cfg_and_perm_commands_across_oc_room_thread(self):
        # 1. Room単位で feature.common を OFF -> m_sub で !ping 拒否、m_main では可
        reply = self._dispatch("!cfg room feature common off", sender_mid=self.admin_mid, chat_mid="m_sub")
        self.assertIn("OFF", reply)

        ping_main = self._dispatch("!ping", sender_mid=self.member_mid, chat_mid="m_main")
        self.assertEqual(ping_main, "pong")

        ping_sub = self._dispatch("!ping", sender_mid=self.member_mid, chat_mid="m_sub")
        self.assertIn("無効化", ping_sub)

        # 2. m_sub の配下スレッド t_ok だけ feature.common を ON に戻す
        reply = self._dispatch(
            "!cfg thread feature common on",
            sender_mid=self.admin_mid,
            chat_mid="m_sub",
            thread_mid="t_ok",
        )
        self.assertIn("ON", reply)

        ping_thread = self._dispatch(
            "!ping",
            sender_mid=self.member_mid,
            chat_mid="m_sub",
            thread_mid="t_ok",
        )
        self.assertEqual(ping_thread, "pong")

        # 3. !oc tree に OC -> Room -> Thread が階層表示される
        tree = self._dispatch("!oc tree", sender_mid=self.admin_mid, chat_mid="m_sub", thread_mid="t_ok")
        self.assertIn("OC:", tree)
        self.assertIn("Room:", tree)
        self.assertIn("Thread:", tree)

        # 4. !perm room deny でサブトーク内だけ MODERATOR から mute 権限を剥奪
        self._dispatch(
            f"!perm room deny {self.mod_mid} protection.mute",
            sender_mid=self.admin_mid,
            chat_mid="m_sub",
        )
        denied_mute = self._dispatch(
            f"!mute {self.member_mid}",
            sender_mid=self.mod_mid,
            chat_mid="m_sub",
        )
        self.assertIn("個別制限", denied_mute)

        # m_main では同じ MODERATOR が mute 実行可能
        ok_mute = self._dispatch(
            f"!mute {self.member_mid}",
            sender_mid=self.mod_mid,
            chat_mid="m_main",
        )
        self.assertIn("ミュート設定", ok_mute)
        self.assertEqual(self.space.members.get_role(self.member_mid), Role.BANNED)

        # 5. !oc audit に変更履歴が記録されている
        audit = self._dispatch("!oc audit 5", sender_mid=self.admin_mid)
        self.assertIn("監査ログ", audit)
        self.assertIn("protection.mute", audit)

    def test_dynamic_ban_kick_and_rate_limit_settings(self):
        # BANユーザーを準備
        self.space.members.set_role(self.member_mid, Role.BANNED)

        # 既定では kick=OFF
        self._dispatch("hello", sender_mid=self.member_mid)
        self.client.square.destroySquareMessage.assert_called_once()
        self.client.square.deleteOtherFromSquare.assert_not_called()

        # チャットから ban.kick ON に変更 -> 即座にキック発動
        self._dispatch("!cfg set ban.kick on", sender_mid=self.admin_mid)
        self._dispatch("hello again", sender_mid=self.member_mid)
        self.client.square.deleteOtherFromSquare.assert_called_once_with("s_test_oc", self.member_mid)

        # レート制限を m_sub だけ OFF にする
        self._dispatch("!cfg set rate.max_commands 1", sender_mid=self.admin_mid)
        self._dispatch("!cfg room rate.enabled off", sender_mid=self.admin_mid, chat_mid="m_sub")

        # MODERATOR は exempt_role=ADMIN より下なので m_main では2回目で制限される
        self.assertEqual(self._dispatch("!ping", sender_mid=self.mod_mid, chat_mid="m_main"), "pong")
        limited_reply = self._dispatch("!ping", sender_mid=self.mod_mid, chat_mid="m_main")
        self.assertIn("連続投稿", limited_reply)

        # 一方 m_sub ではレート制限 OFF なので制限されず通る
        self.assertEqual(self._dispatch("!ping", sender_mid=self.mod_mid, chat_mid="m_sub"), "pong")

    def test_welcome_message_respects_room_setting(self):
        self._dispatch("!cfg room join.welcome_enabled on", sender_mid=self.admin_mid, chat_mid="m_sub")
        self._dispatch(
            "!cfg room join.welcome_message ようこそ{name}さん！",
            sender_mid=self.admin_mid,
            chat_mid="m_sub",
        )

        self.client.square_helper.sendMessage.reset_mock()
        join_ctx = JoinContext(
            bot=self.bot,
            chat_mid="m_sub",
            square_mid="s_test_oc",
            member_mid="p_newcomer",
            member_name="Taro",
            _space=self.space,
            _room=self.space.get_room("m_sub"),
        )
        for mod in self.bot.modules:
            mod.on_join(join_ctx)

        self.client.square_helper.sendMessage.assert_called_once()
        sent = self.client.square_helper.sendMessage.call_args[1]["text"]
        self.assertEqual(sent, "ようこそTaroさん！")

    def test_real_production_v1_square_json_loads_cleanly(self):
        real_file = Path("/Users/fujinami/github/linepy/line_bot/data/squares/s03bc8badefdac1251be4b48ec879dccd.json")
        if not real_file.exists():
            self.skipTest("Production sample file not present")
        target = self.tmp / "squares" / real_file.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(real_file, target)

        space = self.bot.get_space("s03bc8badefdac1251be4b48ec879dccd")
        self.assertGreater(space.members.count(), 10)
        self.assertEqual(space.members.get_role("p0ae1b9c72345ea144fe5cbdbfb03d9d6"), Role.MODERATOR)

    def test_owner_cross_oc_global_all_and_remote_editing(self):
        # 別OC (alpha / beta) とその配下のサブトーク・スレッドを作成
        alpha = self.bot.get_space("s_oc_alpha")
        alpha.set_name("AlphaOC")
        alpha.set_setting("ban.kick", True)
        alpha_room = alpha.get_room("m_alpha_main")
        alpha_room.policy.grant_role(Role.MODERATOR, "chat.all_mention")

        beta = self.bot.get_space("s_oc_beta")
        beta.set_name("BetaOC")
        beta_sub = beta.get_room("m_beta_sub")
        beta_th = beta_sub.get_thread("t_beta_1")
        beta_th.set_setting("ban.kick", True)

        # 1. 通常 ADMIN は全OC横断・リモート操作を拒否される
        for forbidden in (
            "!oc list",
            "!oc all preset strict",
            "!cfg global ban.kick on",
            "!cfg all ban.kick on",
            "!cfg target s_oc_alpha ban.kick off",
            "!cfg @s_oc_alpha ban.kick off",
            "!perm all revoke moderator chat.all_mention",
            "!perm @s_oc_alpha keys",
        ):
            res = self._dispatch(forbidden, sender_mid=self.admin_mid)
            self.assertIn("Botオーナー", res, f"Expected owner-only denial for: {forbidden}")

        # 2. オーナーが !oc list で全OCを確認
        oc_list = self._dispatch("!oc list", sender_mid=self.owner_mid)
        self.assertIn("s_oc_alpha", oc_list)
        self.assertIn("s_oc_beta", oc_list)
        self.assertIn("s_test_oc", oc_list)

        # 3. !cfg global は未上書きのOCへ波及し、個別上書きのあるOCは温存する
        self._dispatch("!cfg global rate.max_commands 9", sender_mid=self.owner_mid)
        self.assertEqual(beta.get_setting("rate.max_commands"), 9)
        self.assertEqual(alpha.get_setting("rate.max_commands"), 9)
        self.assertTrue(alpha.get_setting("ban.kick"))  # 個別設定はそのまま

        # 4. !cfg all は全OC・全トーク・全スレッドの競合上書きを解除して強制統一
        all_res = self._dispatch("!cfg all ban.kick off", sender_mid=self.owner_mid)
        self.assertIn("強制統一", all_res)
        self.assertFalse(alpha.get_setting("ban.kick"))
        self.assertFalse(beta.get_setting("ban.kick"))
        self.assertFalse(beta_th.get_setting("ban.kick"))

        # 5. !cfg all feature で全OC緊急キルスイッチ
        self._dispatch("!cfg all feature common off", sender_mid=self.owner_mid)
        self.assertIn("無効化", self._dispatch("!ping", sender_mid=self.member_mid, square_mid="s_oc_alpha", chat_mid="m_alpha_main"))
        self.assertIn("無効化", self._dispatch("!ping", sender_mid=self.member_mid, square_mid="s_oc_beta", chat_mid="m_beta_sub", thread_mid="t_beta_1"))

        # 一括解除で復帰
        self._dispatch("!cfg all unset feature.common", sender_mid=self.owner_mid)
        self.assertEqual(self._dispatch("!ping", sender_mid=self.member_mid, square_mid="s_oc_alpha", chat_mid="m_alpha_main"), "pong")

        # 6. リモート指定 (target <短縮ID> / @<短縮ID>) で別OC・別トーク・別スレッドを書き換え
        r_oc = self._dispatch("!cfg target s_oc_a ban.kick on", sender_mid=self.owner_mid)
        self.assertIn("ON", r_oc)
        self.assertTrue(alpha.get_setting("ban.kick"))
        self.assertFalse(beta.get_setting("ban.kick"))

        r_room = self._dispatch("!cfg @m_beta_s feature common off", sender_mid=self.owner_mid)
        self.assertIn("OFF", r_room)
        self.assertFalse(beta_sub.get_setting("feature.common"))

        r_th = self._dispatch("!cfg @t_beta_1 feature common on", sender_mid=self.owner_mid)
        self.assertIn("ON", r_th)
        self.assertTrue(beta_th.get_setting("feature.common"))

        # 7. !perm all revoke で Room にあった grant も含めて全OC横断で剥奪
        p_all = self._dispatch("!perm all revoke moderator chat.all_mention", sender_mid=self.owner_mid)
        self.assertIn("強制剥奪", p_all)
        alpha.members.set_role(self.mod_mid, Role.MODERATOR)
        self.assertFalse(alpha_room.authorize(self.mod_mid, "chat.all_mention").allowed)

        # 8. !perm @<別OC> allow でリモート個別許可
        guest_mid = "p99999999999999999999999999999999"
        self._dispatch(f"!perm @s_oc_a allow {guest_mid} chat.all_mention", sender_mid=self.owner_mid)
        self.assertTrue(alpha.authorize(guest_mid, "chat.all_mention").allowed)
        self.assertFalse(beta.authorize(guest_mid, "chat.all_mention").allowed)

        # 9. !oc all preset strict で全OCへ一括プリセット適用
        preset_res = self._dispatch("!oc all preset strict", sender_mid=self.owner_mid)
        self.assertIn("全OC", preset_res)
        self.assertTrue(beta.get_setting("rate.auto_mute"))
        self.assertEqual(beta.get_setting("rate.max_commands"), 2)

        # 10. !oc target <別OC> tree でリモートツリー参照
        remote_tree = self._dispatch("!oc target s_oc_b tree", sender_mid=self.owner_mid)
        self.assertIn("BetaOC", remote_tree)
        self.assertIn("t_beta_1", remote_tree)


if __name__ == "__main__":
    unittest.main()
