#!/usr/bin/env python3
"""Gchat 多人群聊房间引擎（Griffin Group Chat Manager）。

负责：
1. 地点解析：
   - 某人形的家（如 M4的家 / 45家 / HK416的家）→ <XX的家>/lounge/GchatYYYYMMDD-NN.md + 自动记录 visitor_log.jsonl；
   - 公共区或自定义地点（如 咖啡厅 / 训练场）→ 格里芬公共区/<地点>/GchatYYYYMMDD-NN.md。
2. 原子写入与并发安全：通过文件锁 + 5 GB 容量闸门原子追加每轮对话与可选 .objct 赠礼。
3. 散场自动沉淀：为每位参与人形写入 memory/sessions/GchatYYYYMMDD-NN.md 纪要，并更新在场众人两两 relations.json。
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from capability import is_plugin_enabled  # noqa: E402
from griffin_home import (  # noqa: E402
    ALIAS_MAP,
    CORE_DOLLS,
    GriffinHomeManager,
    TZ_SHANGHAI,
    now_iso,
    resolve_character_name,
)


def _safe_place_name(name: str) -> str:
    cleaned = (name or "").strip().replace("\\", "/")
    cleaned = cleaned.strip("/")
    if not cleaned or "/" in cleaned or ".." in cleaned or re.search(r"[\x00-\x1f]", cleaned):
        raise ValueError(f"非法地点名: {name!r}")
    return cleaned


class GchatRoomManager:
    def __init__(
        self,
        griffin_root: Optional[Path] = None,
        state_path: Optional[Path] = None,
        max_bytes: Optional[int] = None,
        keys_dir: Optional[Path] = None,
    ) -> None:
        self.keys_dir = Path(keys_dir) if keys_dir is not None else None
        self.mgr = GriffinHomeManager(
            griffin_root=griffin_root,
            state_path=state_path,
            max_bytes=max_bytes,
            keys_dir=self.keys_dir,
        )
        self.rooms_meta_path = self.mgr.meta_dir / "gchat_rooms.json"
        self.lock_path = self.mgr.meta_dir / ".gchat.lock"

    @contextmanager
    def _locked(self):
        self.mgr.meta_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lock_f:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)

    def _load_rooms(self) -> Dict[str, Any]:
        if self.rooms_meta_path.is_file():
            return json.loads(self.rooms_meta_path.read_text(encoding="utf-8"))
        return {"rooms": {}}

    def _save_rooms(self, data: Dict[str, Any]) -> None:
        self.mgr.meta_dir.mkdir(parents=True, exist_ok=True)
        self.rooms_meta_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def _resolve_location(self, location: str) -> Tuple[str, Optional[str], Path, str]:
        """返回 (location_type, host_canonical_or_None, room_dir, display_location)."""
        self.mgr.init_public_area()
        raw = (location or "").strip()
        if not raw or raw in ("格里芬公共区", "公共区", "大厅", "基地大厅"):
            room_dir = self.mgr.public_dir / "大厅"
            return "public", None, room_dir, "格里芬公共区/大厅"

        # 尝试匹配某人形的家
        reg = self.mgr._load_registry()
        homes = reg.get("homes", {})
        # 1) 直接匹配已有 home_dir 名（如 M4的家）
        for canonical, info in homes.items():
            if raw == info.get("home_dir"):
                home_path = self.mgr.root / info["home_dir"]
                return "doll_home", canonical, home_path / "lounge", f"{info['home_dir']}（客厅）"

        # 2) 去掉尾部「的客厅 / 客厅 / 的家 / 家」后匹配核心角色或别名或已注册角色
        stripped = re.sub(r"(的客厅|客厅|的家|家)$", "", raw).strip()
        if stripped:
            cand = resolve_character_name(stripped)
            if cand in CORE_DOLLS or cand in homes or stripped.lower() in ALIAS_MAP or raw.endswith(("的家", "家")):
                host_info = self.mgr.ensure_home(cand)
                home_path = Path(host_info["home_path"])
                return "doll_home", host_info["canonical"], home_path / "lounge", f"{host_info['home_dir']}（客厅）"

        # 3) 公共区子地点（如 咖啡厅、训练场、酒吧）
        place = _safe_place_name(re.sub(r"^格里芬公共区/?", "", raw))
        room_dir = self.mgr.public_dir / place
        return "public", None, room_dir, f"格里芬公共区/{place}"

    def _next_room_id(self, room_dir: Path, rooms_data: Dict[str, Any]) -> str:
        date_str = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
        existing_ids = set(rooms_data.get("rooms", {}).keys())
        seq = 1
        while True:
            rid = f"Gchat{date_str}-{seq:02d}"
            if rid not in existing_ids and not (room_dir / f"{rid}.md").exists():
                return rid
            seq += 1

    def _actor_profile(self, canonical: str) -> Dict[str, Any]:
        info = self.mgr.ensure_home(canonical)
        st = self.mgr._read_state()
        card_index = st.get("card_index") or {}
        assets_root = Path(
            st.get("assets_root")
            or os.environ.get("GFL_ASSETS_ROOT")
            or (Path.home() / "griffin_workspace" / "rp" / "assets")
        )
        card_path = card_index.get(canonical) or str(assets_root / "biographies" / "gfl1" / canonical / "arc_dossier.json")
        quotes_dir = st.get("quotes_dir") or str(assets_root / "quotes")
        q_candidate = Path(quotes_dir) / f"{canonical}.txt"
        home_path = Path(info["home_path"])
        return {
            "character": canonical,
            "home_dir": info["home_dir"],
            "home_path": str(home_path),
            "card_path": card_path,
            "quotes_path": str(q_candidate) if q_candidate.is_file() else None,
            "house_rules_path": str(home_path / "house_rules.md"),
            "relations_path": str(home_path / "relations/relations.json"),
        }

    def start_room(
        self,
        location: str,
        participants: List[str],
        topic: str = "",
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not participants:
            return {"ok": False, "error": "EMPTY_PARTICIPANTS", "message": "至少需要指定 1 位参与人形。"}

        with self._locked():
            try:
                loc_type, host_c, room_dir, display_loc = self._resolve_location(location)
            except ValueError as exc:
                return {"ok": False, "error": "INVALID_LOCATION", "message": str(exc)}

            norm_participants: List[str] = []
            for p in participants:
                c = resolve_character_name(p)
                if c not in norm_participants:
                    norm_participants.append(c)

            actor_profiles = [self._actor_profile(c) for c in norm_participants]
            rooms_data = self._load_rooms()
            room_id = self._next_room_id(room_dir, rooms_data)
            room_file = room_dir / f"{room_id}.md"

            host_rule_hint = ""
            if loc_type == "doll_home" and host_c:
                host_info = self.mgr.ensure_home(host_c)
                host_path = Path(host_info["home_path"])
                host_rule_hint = f"`{host_info['home_dir']}/house_rules.md`"
                for guest in norm_participants:
                    if guest != host_c:
                        self.mgr._log_visit(
                            host_path,
                            guest,
                            action="gchat_join",
                            area="lounge",
                            result="ALLOWED",
                            detail=f"参加群聊 {room_id}（{topic or '自由闲聊'}）",
                        )

            part_labels = [
                f"{c}（主人）" if (host_c and c == host_c) else c for c in norm_participants
            ]
            created_at = now_iso()
            header = (
                f"# Gchat 房间：{room_id}\n\n"
                f"- **地点**：{display_loc}\n"
                f"- **开场时间**：{created_at}\n"
                f"- **参与人形**：{'、'.join(part_labels)}\n"
                f"- **主题**：{topic or '自由交谈'}\n"
            )
            if host_rule_hint:
                header += f"- **主人家规参考**：{host_rule_hint}\n"
            header += "\n---\n"

            ok, quota_or_err = self.mgr._guard_write(len(header.encode("utf-8")) + 512)
            if not ok:
                return quota_or_err

            room_dir.mkdir(parents=True, exist_ok=True)
            self.mgr.reg.maybe_seal_dir(room_dir, owner=host_c or "格里芬后勤", tier="L1")
            room_file.write_text(header, encoding="utf-8")
            self.mgr.reg.maybe_seal_doc(room_file, immutable=False)

            room_meta = {
                "room_id": room_id,
                "status": "active",
                "location_input": location,
                "location_type": loc_type,
                "display_location": display_loc,
                "host": host_c,
                "file_path": str(room_file),
                "participants": norm_participants,
                "topic": topic or "自由交谈",
                "conversation_id": conversation_id,
                "created_at": created_at,
                "closed_at": None,
                "turn_count": 0,
                "speaker_counts": {},
            }
            rooms_data["rooms"][room_id] = room_meta
            self._save_rooms(rooms_data)

            return {
                "ok": True,
                "room_id": room_id,
                "file_path": str(room_file),
                "display_location": display_loc,
                "location_type": loc_type,
                "host": host_c,
                "participants": norm_participants,
                "actor_profiles": actor_profiles,
                "quota": quota_or_err,
            }

    def append_turn(
        self,
        room_id: str,
        speaker: str,
        content: str,
        gift: Optional[Dict[str, Any]] = None,
        transfer: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not (content or "").strip():
            return {"ok": False, "error": "EMPTY_CONTENT", "message": "发言内容不能为空。"}

        with self._locked():
            rooms_data = self._load_rooms()
            room = rooms_data.get("rooms", {}).get(room_id)
            if not room:
                return {"ok": False, "error": "ROOM_NOT_FOUND", "message": f"未找到 Gchat 房间: {room_id}"}
            if room.get("status") != "active":
                return {"ok": False, "error": "ROOM_CLOSED", "message": f"Gchat 房间 {room_id} 已结束，不能继续发言。"}

            room_file = Path(room["file_path"])
            ts_hms = datetime.now(TZ_SHANGHAI).strftime("%H:%M:%S")
            speaker_norm = "指挥官" if speaker.strip() in ("指挥官", "commander", "user") else resolve_character_name(speaker)

            gift_res = None
            gift_note = ""
            if gift and isinstance(gift, dict) and gift.get("item_name"):
                to_char = resolve_character_name(str(gift.get("to") or room.get("host") or speaker_norm))
                host_info = self.mgr.ensure_home(to_char)
                host_path = Path(host_info["home_path"])
                raw_item = str(gift["item_name"])
                from griffin_home import _normalize_item_filename  # local import

                try:
                    fname = _normalize_item_filename(raw_item)
                except ValueError as exc:
                    return {"ok": False, "error": "INVALID_ITEM_NAME", "message": str(exc)}

                payload = {
                    "name": fname[:-6],
                    "category": gift.get("category", "gift"),
                    "description": gift.get("description", ""),
                    "owner": to_char,
                    "from": speaker_norm,
                    "quantity": int(gift.get("quantity", 1)),
                    "tags": gift.get("tags", ["Gchat赠礼"]),
                    "created_at": now_iso(),
                    "note": gift.get("note", f"在 {room_id} 聚会中赠予"),
                }
                ser = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
                ok_g, q_g = self.mgr._guard_write(len(ser.encode("utf-8")) + len(content.encode("utf-8")) + 256)
                if not ok_g:
                    return q_g
                basket = host_path / "lounge/礼物篮"
                basket.mkdir(parents=True, exist_ok=True)
                self.mgr.reg.maybe_seal_dir(basket, owner=to_char, tier="L1")
                item_path = basket / fname
                item_path.write_text(ser, encoding="utf-8")
                self.mgr.reg.maybe_seal_objct(item_path, owner=to_char, origin="MCP", event="GCHAT_GIFT", holder=to_char)
                if speaker_norm != to_char:
                    self.mgr._log_visit(
                        host_path,
                        speaker_norm,
                        action="gchat_gift",
                        area="lounge/礼物篮",
                        result="ALLOWED",
                        detail=f"在 {room_id} 赠予 {fname}",
                    )
                gift_res = {"to": to_char, "item_path": str(item_path), "item": payload}
                gift_note = f"\n> *[物品流转]* {speaker_norm} 向 {to_char} 的 `lounge/礼物篮/` 放入了 `{fname}`\n"

            transfer_res = None
            transfer_note = ""
            if transfer and isinstance(transfer, dict) and transfer.get("to") and transfer.get("amount") is not None:
                if not is_plugin_enabled("gfl-griffin-economy"):
                    return {
                        "ok": False,
                        "error": "ECONOMY_MODULE_DISABLED",
                        "message": "经济模块（gfl-griffin-economy）未启用，无法在 Gchat 中执行采购币转账。",
                    }
                from griffin_economy import CURRENCY_NAME, GriffinEconomyManager  # local import

                try:
                    tx_amount = int(transfer["amount"])
                except (TypeError, ValueError):
                    return {"ok": False, "error": "INVALID_AMOUNT", "message": f"Gchat 转账金额非法: {transfer.get('amount')!r}"}

                econ = GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                # Lock order strictly maintained: .gchat.lock (already held) -> .ledger.lock
                tx_memo = str(transfer.get("memo") or f"在 {room_id} 聚会现场转账")
                tx_res = econ.transfer(
                    sender=speaker_norm,
                    recipient=str(transfer["to"]),
                    amount=tx_amount,
                    memo=tx_memo,
                    conversation_id=room.get("conversation_id"),
                    _bypass_chat_mode=(room.get("conversation_id") is None),
                )
                if not tx_res.get("ok"):
                    return tx_res
                transfer_res = tx_res
                transfer_note = (
                    f"\n> *[资金流转]* {tx_res['sender']} 向 {tx_res['recipient']} 转账 "
                    f"{tx_res['amount']} {CURRENCY_NAME}（tx: `{tx_res['tx_id'][:12]}`，备注：{tx_res['memo']}）\n"
                )

            block = f"\n### [{ts_hms}] {speaker_norm}\n{content.strip()}\n{gift_note}{transfer_note}"
            ok, quota_or_err = self.mgr._guard_write(len(block.encode("utf-8")))
            if not ok:
                return quota_or_err

            with room_file.open("a", encoding="utf-8") as f:
                f.write(block)
            self.mgr.reg.maybe_seal_doc(room_file, immutable=False)

            room["turn_count"] = int(room.get("turn_count", 0)) + 1
            sc = room.setdefault("speaker_counts", {})
            sc[speaker_norm] = int(sc.get(speaker_norm, 0)) + 1
            self._save_rooms(rooms_data)

            return {
                "ok": True,
                "room_id": room_id,
                "file_path": str(room_file),
                "speaker": speaker_norm,
                "turn_count": room["turn_count"],
                "gift": gift_res,
                "transfer": transfer_res,
                "quota": quota_or_err,
            }

    def read_room(self, room_id: str, tail_lines: int = 80) -> Dict[str, Any]:
        rooms_data = self._load_rooms()
        room = rooms_data.get("rooms", {}).get(room_id)
        if not room:
            return {"ok": False, "error": "ROOM_NOT_FOUND", "message": f"未找到 Gchat 房间: {room_id}"}
        fp = Path(room["file_path"])
        text = fp.read_text(encoding="utf-8") if fp.is_file() else ""
        lines = text.splitlines()
        snippet = "\n".join(lines[-tail_lines:]) if tail_lines > 0 else text
        return {
            "ok": True,
            "room": room,
            "total_lines": len(lines),
            "content": snippet,
        }

    def add_participant(self, room_id: str, character: str) -> Dict[str, Any]:
        with self._locked():
            rooms_data = self._load_rooms()
            room = rooms_data.get("rooms", {}).get(room_id)
            if not room or room.get("status") != "active":
                return {"ok": False, "error": "ROOM_NOT_ACTIVE", "message": f"房间 {room_id} 不存在或已结束"}
            c = resolve_character_name(character)
            if c not in room["participants"]:
                room["participants"].append(c)
            profile = self._actor_profile(c)
            if room.get("location_type") == "doll_home" and room.get("host") and c != room["host"]:
                host_info = self.mgr.ensure_home(room["host"])
                self.mgr._log_visit(
                    Path(host_info["home_path"]),
                    c,
                    action="gchat_join",
                    area="lounge",
                    result="ALLOWED",
                    detail=f"中途加入群聊 {room_id}",
                )
            room_file = Path(room["file_path"])
            with room_file.open("a", encoding="utf-8") as f:
                f.write(f"\n> *[{datetime.now(TZ_SHANGHAI).strftime('%H:%M:%S')}] 系统提示：{c} 加入了本场 Gchat。*\n")
            self.mgr.reg.maybe_seal_doc(room_file, immutable=False)
            self._save_rooms(rooms_data)
            return {"ok": True, "room_id": room_id, "added": c, "actor_profile": profile, "participants": room["participants"]}

    def remove_participant(self, room_id: str, character: str) -> Dict[str, Any]:
        with self._locked():
            rooms_data = self._load_rooms()
            room = rooms_data.get("rooms", {}).get(room_id)
            if not room or room.get("status") != "active":
                return {"ok": False, "error": "ROOM_NOT_ACTIVE", "message": f"房间 {room_id} 不存在或已结束"}
            c = resolve_character_name(character)
            if c in room["participants"]:
                room["participants"].remove(c)
            room_file = Path(room["file_path"])
            with room_file.open("a", encoding="utf-8") as f:
                f.write(f"\n> *[{datetime.now(TZ_SHANGHAI).strftime('%H:%M:%S')}] 系统提示：{c} 先行离开了本场 Gchat。*\n")
            self.mgr.reg.maybe_seal_doc(room_file, immutable=False)
            self._save_rooms(rooms_data)
            return {"ok": True, "room_id": room_id, "removed": c, "participants": room["participants"]}

    def close_room(self, room_id: str, summary_md: str = "") -> Dict[str, Any]:
        """结束 Gchat 房间：写散场标记 + 回写全员 memory/sessions/Gchat[日期编号].md + 更新两两 relations.json。"""
        with self._locked():
            rooms_data = self._load_rooms()
            room = rooms_data.get("rooms", {}).get(room_id)
            if not room:
                return {"ok": False, "error": "ROOM_NOT_FOUND", "message": f"未找到 Gchat 房间: {room_id}"}
            if room.get("status") == "closed":
                return {"ok": True, "room_id": room_id, "already_closed": True, "room": room}

            closed_at = now_iso()
            participants: List[str] = list(room.get("participants", []))
            display_loc = room.get("display_location", "")
            room_file = Path(room["file_path"])
            auto_summary = summary_md.strip() or (
                f"在 **{display_loc}** 与 {'、'.join(participants)} 共同进行了本场 Gchat（主题：{room.get('topic', '自由交谈')}，共 {room.get('turn_count', 0)} 条发言）。"
            )

            closing_block = (
                f"\n---\n\n## 散场记录（{closed_at}）\n\n"
                f"- **总发言数**：{room.get('turn_count', 0)}\n"
                f"- **聚会纪要**：{auto_summary}\n"
            )
            ok, quota_or_err = self.mgr._guard_write(len(closing_block.encode("utf-8")) + 2048)
            if not ok:
                return quota_or_err

            with room_file.open("a", encoding="utf-8") as f:
                f.write(closing_block)
            self.mgr.reg.maybe_seal_doc(room_file, immutable=True, allow_immutable_override=True)

            # 1) 回写每位参与人形的 memory/sessions/<room_id>.md
            archived_memories: List[str] = []
            for char in participants:
                info = self.mgr.ensure_home(char)
                sess_path = Path(info["home_path"]) / "memory/sessions" / f"{room_id}.md"
                others = [p for p in participants if p != char]
                mem_body = (
                    f"# Gchat 聚会纪要：{room_id}\n\n"
                    f"- **时间**：{room.get('created_at')} ~ {closed_at}\n"
                    f"- **地点**：{display_loc}\n"
                    f"- **同行伙伴**：{'、'.join(others) if others else '指挥官'}\n"
                    f"- **主题**：{room.get('topic', '自由交谈')}\n"
                    f"- **完整记录**：`{room_file}`\n\n"
                    f"## 纪要\n\n{auto_summary}\n"
                )
                sess_path.write_text(mem_body, encoding="utf-8")
                self.mgr.reg.maybe_seal_doc(sess_path, immutable=True, allow_immutable_override=True)
                archived_memories.append(str(sess_path))

            # 2) 更新在场众人两两之间的 relations.json
            updated_pairs: List[str] = []
            for i in range(len(participants)):
                for j in range(i + 1, len(participants)):
                    a, b = participants[i], participants[j]
                    a_path = Path(self.mgr.ensure_home(a)["home_path"])
                    b_path = Path(self.mgr.ensure_home(b)["home_path"])
                    ev_txt = f"在 {display_loc} 共同参与了 {room_id}"
                    self.mgr._update_relation(a_path, b, trust_delta=1, note_append=ev_txt)
                    self.mgr._update_relation(b_path, a, trust_delta=1, note_append=ev_txt)
                    updated_pairs.append(f"{a} <-> {b}")

            room["status"] = "closed"
            room["closed_at"] = closed_at
            room["summary"] = auto_summary
            self._save_rooms(rooms_data)

            return {
                "ok": True,
                "room_id": room_id,
                "file_path": str(room_file),
                "closed_at": closed_at,
                "archived_memories": archived_memories,
                "updated_relation_pairs": updated_pairs,
                "quota": self.mgr.storage_status(),
            }

    def list_rooms(self, active_only: bool = False) -> Dict[str, Any]:
        rooms_data = self._load_rooms().get("rooms", {})
        items = list(rooms_data.values())
        if active_only:
            items = [r for r in items if r.get("status") == "active"]
        return {"ok": True, "count": len(items), "rooms": items}


# ---------------- CLI Entrypoint ----------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Gchat 多人群聊房间 CLI")
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--state", type=Path, default=None)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("start")
    p_st.add_argument("--location", required=True)
    p_st.add_argument("--participants", required=True, help="逗号分隔人形名")
    p_st.add_argument("--topic", default="")
    p_st.add_argument("--session", default=None)

    p_ap = sub.add_parser("append")
    p_ap.add_argument("--room", required=True)
    p_ap.add_argument("--speaker", required=True)
    p_ap.add_argument("--text", required=True)

    p_rd = sub.add_parser("read")
    p_rd.add_argument("--room", required=True)
    p_rd.add_argument("--tail", type=int, default=80)

    p_cl = sub.add_parser("close")
    p_cl.add_argument("--room", required=True)
    p_cl.add_argument("--summary", default="")

    p_ls = sub.add_parser("list")
    p_ls.add_argument("--active", action="store_true")
    return p


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    gm = GchatRoomManager(griffin_root=args.root, state_path=args.state)
    if args.cmd == "start":
        parts = [x.strip() for x in args.participants.split(",") if x.strip()]
        res = gm.start_room(args.location, parts, topic=args.topic, conversation_id=args.session)
    elif args.cmd == "append":
        res = gm.append_turn(args.room, args.speaker, args.text)
    elif args.cmd == "read":
        res = gm.read_room(args.room, tail_lines=args.tail)
    elif args.cmd == "close":
        res = gm.close_room(args.room, summary_md=args.summary)
    elif args.cmd == "list":
        res = gm.list_rooms(active_only=args.active)
    else:
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
