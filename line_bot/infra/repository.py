# -*- coding: utf-8 -*-
"""
Infrastructure Repository Layer for LINE OC Bot.

1 OpenChatSpace = 1 JSON ファイル (data/squares/{square_mid}.json) を
原子的書き込み (temp file -> os.replace) でスレッドセーフに永続化する。

既存の v1 ファイル (users + settings) および旧 data/chats/{chat_mid}.json
(さらには旧 luka.py が誤って data/squares/{chat_mid}.json に書いていた設定) を
透過的にマイグレーションする。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from line_bot.domain.ids import ChatMid, ScopeKind, SquareMid
from line_bot.domain.openchat import (
    ChatRoom,
    GlobalScope,
    OpenChatSpace,
    ScopeNode,
    _normalize_legacy_settings,
)
from line_bot.domain.policy import DEFAULT_PERMISSION_CATALOG, PermissionCatalog, Role
from line_bot.domain.settings import DEFAULT_SETTING_REGISTRY, SettingRegistry

logger = logging.getLogger("line_bot.infra.repository")


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    """tempファイル経由の原子的なJSON書き込みで部分書き込み破損を防ぐ"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _safe_read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else None
    except Exception as exc:
        logger.warning("Failed to read JSON %s: %s", path, exc)
        return None


class GlobalRepository:
    """data/global.json の永続化を担うリポジトリ"""

    def __init__(
        self,
        data_dir: Path,
        *,
        setting_registry: SettingRegistry = DEFAULT_SETTING_REGISTRY,
        permission_catalog: PermissionCatalog = DEFAULT_PERMISSION_CATALOG,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.file_path = self.data_dir / "global.json"
        self._lock = threading.RLock()
        self._scope = GlobalScope(
            setting_registry=setting_registry,
            permission_catalog=permission_catalog,
            on_change=self.save,
        )
        self._load()

    @property
    def scope(self) -> GlobalScope:
        return self._scope

    def _load(self) -> None:
        with self._lock:
            raw = _safe_read_json(self.file_path)
            if raw is not None:
                self._scope.load_dict(raw)

    def save(self) -> None:
        with self._lock:
            try:
                _atomic_write_json(self.file_path, self._scope.to_dict())
            except Exception as exc:
                logger.exception("Failed to save global.json: %s", exc)


class OpenChatRepository:
    """
    OpenChatSpace の生成・キャッシュ・永続化を一元管理するリポジトリ。

    同一 SquareMid に対して常に同一の OpenChatSpace インスタンスを返す。
    """

    def __init__(
        self,
        data_dir: Path,
        global_scope: GlobalScope,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.squares_dir = self.data_dir / "squares"
        self.legacy_chats_dir = self.data_dir / "chats"
        self.global_scope = global_scope

        self._lock = threading.RLock()
        self._spaces: Dict[str, OpenChatSpace] = {}
        self._migrated_rooms: set[str] = set()

    def _space_path(self, square_mid: SquareMid) -> Path:
        return self.squares_dir / f"{square_mid}.json"

    def get_space(self, square_mid: str | SquareMid) -> OpenChatSpace:
        smid = square_mid if isinstance(square_mid, SquareMid) else SquareMid(square_mid)
        key = str(smid)
        with self._lock:
            space = self._spaces.get(key)
            if space is not None:
                return space

            space = OpenChatSpace(
                square_mid=smid,
                global_scope=self.global_scope,
                on_change=self.save_space,
            )
            raw = _safe_read_json(self._space_path(smid))
            if raw is not None:
                space.load_dict(raw)
            self._spaces[key] = space
            return space

    def get_room(self, square_mid: str | SquareMid, chat_mid: str | ChatMid) -> ChatRoom:
        """
        OC配下のトークルームコンテナを取得し、必要なら旧 chats/ や
        旧 squares/m*.json から設定を自動取り込みする。
        """
        space = self.get_space(square_mid)
        cmid = chat_mid if isinstance(chat_mid, ChatMid) else ChatMid(chat_mid)
        room = space.get_room(cmid)

        room_key = str(cmid)
        if room_key not in self._migrated_rooms:
            self._migrated_rooms.add(room_key)
            if room.settings.is_empty():
                self._import_legacy_room_settings(space, room)
        return room

    def _import_legacy_room_settings(self, space: OpenChatSpace, room: ChatRoom) -> None:
        """旧 data/chats/{chat_mid}.json および誤保存された data/squares/{chat_mid}.json を取り込む"""
        cmid = str(room.chat_mid)
        candidates = [
            self.legacy_chats_dir / f"{cmid}.json",
            self.squares_dir / f"{cmid}.json",
        ]
        merged: Dict[str, Any] = {}
        for path in candidates:
            raw = _safe_read_json(path)
            if not raw:
                continue
            raw_settings = raw.get("settings")
            if isinstance(raw_settings, dict) and raw_settings:
                merged.update(_normalize_legacy_settings(raw_settings))

        if not merged:
            return

        with space.lock:
            for k, v in merged.items():
                if k not in room.settings.local_overrides():
                    try:
                        room.settings.set_raw(k, v)
                    except Exception as exc:
                        logger.debug("Skipped legacy room setting %s=%r for %s: %s", k, v, cmid[:12], exc)
        logger.info("Migrated %d legacy room setting(s) into %s / %s", len(merged), space.square_mid.short, cmid[:12])

    def save_space(self, space: OpenChatSpace) -> None:
        with space.lock:
            payload = space.to_dict()
            path = self._space_path(space.square_mid)
            try:
                _atomic_write_json(path, payload)
            except Exception as exc:
                logger.exception("Failed to save OpenChatSpace %s: %s", space.square_mid.short, exc)

    def loaded_spaces(self) -> List[OpenChatSpace]:
        with self._lock:
            return list(self._spaces.values())

    def list_persisted_square_mids(self) -> List[SquareMid]:
        """永続化済みの正当な SquareMid (s始まり) 一覧を返す"""
        if not self.squares_dir.exists():
            return []
        result: List[SquareMid] = []
        for path in sorted(self.squares_dir.glob("s*.json")):
            try:
                result.append(SquareMid(path.stem))
            except ValueError:
                continue
        return result

    # ========== 全OC横断・リモート検索操作 (オーナー向け) ==========

    def get_all_spaces(
        self, extra_square_mids: Iterable[str] = ()
    ) -> List[OpenChatSpace]:
        """永続化済み・メモリ上・追加指定の全 OpenChatSpace を一括取得する"""
        mids: set[str] = set()
        for smid in self.list_persisted_square_mids():
            mids.add(str(smid))
        with self._lock:
            mids.update(self._spaces.keys())
        for raw in extra_square_mids:
            if not raw:
                continue
            try:
                mids.add(str(SquareMid(raw)))
            except ValueError:
                continue
        return [self.get_space(mid) for mid in sorted(mids)]

    def find_scope_by_id(
        self,
        target_id: str,
        *,
        extra_square_mids: Iterable[str] = (),
        chat_to_square: Optional[Dict[str, str]] = None,
    ) -> Tuple[Optional[ScopeNode], Optional[str]]:
        """
        ID（完全一致または一意な前方一致）から任意の ScopeNode
        (OpenChatSpace / ChatRoom / ChatThread) を横断検索する。
        """
        query = target_id.strip().lstrip("@")
        if not query:
            return None, "対象IDが空です。"
        q_low = query.lower()

        if q_low == "global":
            return self.global_scope, None

        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)

        # chat_to_square マッピングにあってまだ Room が生成されていないチャットも補完
        if chat_to_square and q_low.startswith("m"):
            for cmid, smid in chat_to_square.items():
                if cmid.lower().startswith(q_low):
                    try:
                        self.get_room(smid, cmid)
                    except ValueError:
                        pass

        # 1. SquareMid (s...) 検索
        if q_low.startswith("s"):
            exact = [s for s in spaces if str(s.square_mid).lower() == q_low]
            if exact:
                return exact[0], None
            prefix = [s for s in spaces if str(s.square_mid).lower().startswith(q_low)]
            if len(prefix) == 1:
                return prefix[0], None
            if len(prefix) > 1:
                cands = ", ".join(s.square_mid.short for s in prefix[:5])
                return None, f"複数のOCに一致します。もう少し長く指定してください: {cands}"
            return None, f"該当するOCが見つかりません: {query}"

        # 2. ChatMid (m...) 検索
        if q_low.startswith("m"):
            rooms: List[ChatRoom] = []
            for s in spaces:
                rooms.extend(s.list_rooms())
            exact = [r for r in rooms if str(r.chat_mid).lower() == q_low]
            if exact:
                return exact[0], None
            prefix = [r for r in rooms if str(r.chat_mid).lower().startswith(q_low)]
            if len(prefix) == 1:
                return prefix[0], None
            if len(prefix) > 1:
                cands = ", ".join(r.chat_mid.short for r in prefix[:5])
                return None, f"複数のトークに一致します。もう少し長く指定してください: {cands}"
            return None, f"該当するトークが見つかりません: {query}"

        # 3. ThreadMid (t...) 検索
        if q_low.startswith("t"):
            threads = []
            for s in spaces:
                for r in s.list_rooms():
                    threads.extend(r.list_threads())
            exact = [t for t in threads if str(t.thread_mid).lower() == q_low]
            if exact:
                return exact[0], None
            prefix = [t for t in threads if str(t.thread_mid).lower().startswith(q_low)]
            if len(prefix) == 1:
                return prefix[0], None
            if len(prefix) > 1:
                cands = ", ".join(t.thread_mid.short for t in prefix[:5])
                return None, f"複数のスレッドに一致します。もう少し長く指定してください: {cands}"
            return None, f"該当するスレッドが見つかりません: {query}"

        return None, f"対象IDは s...(OC) / m...(トーク) / t...(スレッド) で指定してください: {query}"

    def apply_setting_to_all(
        self,
        key: str,
        raw_value: Any,
        *,
        actor_mid: str,
        actor_name: str,
        extra_square_mids: Iterable[str] = (),
    ) -> "CrossOCBatchResult":
        """
        全OC横断で設定を強制適用する。
        GlobalScope に新値を書き込み、全 OC / Room / Thread の個別上書きを
        解除することで、例外なく全階層で新値が即時有効になる。
        """
        parsed = self.global_scope.set_setting(key, raw_value)
        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)
        cleared_oc = 0
        cleared_room = 0
        cleared_thread = 0

        for space in spaces:
            with space.lock:
                changed = False
                if space.settings.unset(key):
                    cleared_oc += 1
                    changed = True
                for room in space.list_rooms():
                    if room.settings.unset(key):
                        cleared_room += 1
                        changed = True
                    for thread in room.list_threads():
                        if thread.settings.unset(key):
                            cleared_thread += 1
                            changed = True
                if changed:
                    space.audit.record(
                        actor_mid=actor_mid,
                        actor_name=actor_name,
                        scope_kind=ScopeKind.GLOBAL.value,
                        scope_id="all",
                        action="cfg.all_set",
                        detail=f"{key}={parsed}",
                    )

        return CrossOCBatchResult(
            total_ocs=len(spaces),
            affected_ocs=cleared_oc,
            affected_rooms=cleared_room,
            affected_threads=cleared_thread,
            value=parsed,
        )

    def unset_setting_for_all(
        self,
        key: str,
        *,
        actor_mid: str,
        actor_name: str,
        extra_square_mids: Iterable[str] = (),
    ) -> "CrossOCBatchResult":
        """Global および全 OC / Room / Thread から指定キーの上書きを一括解除する"""
        self.global_scope.unset_setting(key)
        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)
        cleared_oc = 0
        cleared_room = 0
        cleared_thread = 0

        for space in spaces:
            with space.lock:
                changed = False
                if space.settings.unset(key):
                    cleared_oc += 1
                    changed = True
                for room in space.list_rooms():
                    if room.settings.unset(key):
                        cleared_room += 1
                        changed = True
                    for thread in room.list_threads():
                        if thread.settings.unset(key):
                            cleared_thread += 1
                            changed = True
                if changed:
                    space.audit.record(
                        actor_mid=actor_mid,
                        actor_name=actor_name,
                        scope_kind=ScopeKind.GLOBAL.value,
                        scope_id="all",
                        action="cfg.all_unset",
                        detail=key,
                    )

        return CrossOCBatchResult(
            total_ocs=len(spaces),
            affected_ocs=cleared_oc,
            affected_rooms=cleared_room,
            affected_threads=cleared_thread,
        )

    def apply_role_policy_to_all(
        self,
        role: Role,
        pattern: str,
        *,
        is_grant: bool,
        actor_mid: str,
        actor_name: str,
        extra_square_mids: Iterable[str] = (),
    ) -> "CrossOCBatchResult":
        """全OC横断でロール権限を強制付与/剥奪し、配下の競合ルールを解除する"""
        if is_grant:
            self.global_scope.policy.grant_role(role, pattern)
        else:
            self.global_scope.policy.revoke_role(role, pattern)

        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)
        cleared_oc = 0
        cleared_room = 0
        cleared_thread = 0
        action_name = "perm.all_grant" if is_grant else "perm.all_revoke"

        for space in spaces:
            with space.lock:
                changed = False
                if space.policy.remove_role_rule(role, pattern):
                    cleared_oc += 1
                    changed = True
                for room in space.list_rooms():
                    if room.policy.remove_role_rule(role, pattern):
                        cleared_room += 1
                        changed = True
                    for thread in room.list_threads():
                        if thread.policy.remove_role_rule(role, pattern):
                            cleared_thread += 1
                            changed = True
                if changed:
                    space.audit.record(
                        actor_mid=actor_mid,
                        actor_name=actor_name,
                        scope_kind=ScopeKind.GLOBAL.value,
                        scope_id="all",
                        action=action_name,
                        detail=f"role={role.short_name} key={pattern}",
                    )

        return CrossOCBatchResult(
            total_ocs=len(spaces),
            affected_ocs=cleared_oc,
            affected_rooms=cleared_room,
            affected_threads=cleared_thread,
        )

    def reset_role_policy_for_all(
        self,
        *,
        actor_mid: str,
        actor_name: str,
        extra_square_mids: Iterable[str] = (),
    ) -> "CrossOCBatchResult":
        """Global および全 OC / Room / Thread のロール差分を一括初期化する"""
        self.global_scope.policy.reset_roles()
        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)
        cleared_oc = 0
        cleared_room = 0
        cleared_thread = 0

        for space in spaces:
            with space.lock:
                changed = False
                if space.policy.role_delta_summary():
                    space.policy.reset_roles()
                    cleared_oc += 1
                    changed = True
                for room in space.list_rooms():
                    if room.policy.role_delta_summary():
                        room.policy.reset_roles()
                        cleared_room += 1
                        changed = True
                    for thread in room.list_threads():
                        if thread.policy.role_delta_summary():
                            thread.policy.reset_roles()
                            cleared_thread += 1
                            changed = True
                if changed:
                    space.audit.record(
                        actor_mid=actor_mid,
                        actor_name=actor_name,
                        scope_kind=ScopeKind.GLOBAL.value,
                        scope_id="all",
                        action="perm.all_reset",
                        detail="all roles reset",
                    )

        return CrossOCBatchResult(
            total_ocs=len(spaces),
            affected_ocs=cleared_oc,
            affected_rooms=cleared_room,
            affected_threads=cleared_thread,
        )

    def apply_preset_to_all(
        self,
        preset_name: str,
        *,
        actor_mid: str,
        actor_name: str,
        extra_square_mids: Iterable[str] = (),
    ) -> Tuple[str, int]:
        """全OCに指定プリセットを一括適用する"""
        spaces = self.get_all_spaces(extra_square_mids=extra_square_mids)
        label = preset_name
        for space in spaces:
            label = space.apply_preset(
                preset_name,
                actor_mid=actor_mid,
                actor_name=actor_name,
            )
        return label, len(spaces)


@dataclass(frozen=True)
class CrossOCBatchResult:
    """全OC横断一括操作の実行サマリー"""

    total_ocs: int
    affected_ocs: int = 0
    affected_rooms: int = 0
    affected_threads: int = 0
    value: Any = None
