#!/usr/bin/env python3
"""Fact (Free Activity / 自由活动) multi-agent autonomous engine.

Architecture:
- Director (main agent) + N read-only `gfl-fact-actor` subagents + central atomic commit here.
- Transcript: <griffin_root>/格里芬公共区/自由活动/FactYYYYMMDD-NN.md
- State:      <griffin_root>/_meta/facts/<fact_id>.json
- Lock:       <griffin_root>/_meta/facts/.fact.lock
- Strict lock order: .fact.lock -> .ledger.lock -> .registry.lock (never nested with .gchat.lock).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import is_plugin_enabled  # noqa: E402
from griffin_home import (  # noqa: E402
    GriffinHomeManager,
    TZ_SHANGHAI,
    now_iso,
    resolve_character_name,
)
from state_store import load_state  # noqa: E402

BASE_ACTIONS = ("visit", "public_post", "encounter", "item_op", "write_private", "rest")
ECONOMY_ACTIONS = ("shop_buy", "transfer")
FACILITY_ACTIONS = ("facility_use",)
ECONOMY_FACILITY_ACTIONS = ("shop_sell",)


class FactSessionManager:
    def __init__(
        self,
        griffin_root: Optional[Path] = None,
        state_path: Optional[Path] = None,
        max_bytes: Optional[int] = None,
        keys_dir: Optional[Path] = None,
    ) -> None:
        self.keys_dir = Path(keys_dir) if keys_dir is not None else None
        self.state_path = Path(state_path) if state_path is not None else None
        self.mgr = GriffinHomeManager(
            griffin_root=griffin_root,
            state_path=state_path,
            max_bytes=max_bytes,
            keys_dir=self.keys_dir,
        )
        self.facts_meta_dir = self.mgr.meta_dir / "facts"
        self.facts_public_dir = self.mgr.public_dir / "自由活动"
        self.lock_path = self.facts_meta_dir / ".fact.lock"

    @contextmanager
    def _locked(self):
        self.facts_meta_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _session_path(self, fact_id: str) -> Path:
        return self.facts_meta_dir / f"{fact_id}.json"

    def _load_session(self, fact_id: str) -> Optional[Dict[str, Any]]:
        p = self._session_path(fact_id)
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def _save_session(self, fact_id: str, data: Dict[str, Any]) -> None:
        self.facts_meta_dir.mkdir(parents=True, exist_ok=True)
        self._session_path(fact_id).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _next_fact_id(self) -> str:
        date_str = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
        seq = 1
        while True:
            fid = f"Fact{date_str}-{seq:02d}"
            if (
                not self._session_path(fid).exists()
                and not (self.facts_public_dir / f"{fid}.md").exists()
            ):
                return fid
            seq += 1

    def _allowed_actions(self) -> Tuple[bool, List[str]]:
        econ_on = is_plugin_enabled("gfl-griffin-economy")
        fac_on = is_plugin_enabled("gfl-griffin-facilities")
        actions = list(BASE_ACTIONS)
        if econ_on:
            actions.extend(ECONOMY_ACTIONS)
        if fac_on:
            actions.extend(FACILITY_ACTIONS)
            if econ_on:
                actions.extend(ECONOMY_FACILITY_ACTIONS)
        return econ_on, actions

    def _actor_profile(self, canonical: str) -> Dict[str, Any]:
        info = self.mgr.ensure_home(canonical)
        st = load_state(self.state_path)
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

    def start_session(
        self,
        participants: List[str],
        rounds: Optional[int] = None,
        topic: str = "",
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if conversation_id is not None:
            blocked = self.mgr._require_chat_mode(conversation_id, "fact_start")
            if blocked:
                return blocked
        if not participants:
            return {"ok": False, "error": "EMPTY_PARTICIPANTS", "message": "至少需要指定 1 位参与自由活动的人形。"}

        st = load_state(self.state_path)
        default_rounds = int(st.get("fact_default_rounds", 3))
        max_rounds = int(st.get("fact_max_rounds", 8))
        req_rounds = default_rounds if rounds is None else int(rounds)
        if req_rounds < 1 or req_rounds > max_rounds:
            return {
                "ok": False,
                "error": "INVALID_ROUNDS",
                "message": f"自由活动轮数必须在 1 ~ {max_rounds} 之间（收到 {req_rounds}）。",
            }

        with self._locked():
            self.mgr.init_public_area()
            norm_participants: List[str] = []
            for p in participants:
                c = resolve_character_name(p)
                if c not in norm_participants:
                    norm_participants.append(c)

            actor_profiles = [self._actor_profile(c) for c in norm_participants]
            locations: Dict[str, str] = {}
            for prof in actor_profiles:
                locations[prof["character"]] = f"{prof['home_dir']}（客厅）"

            fact_id = self._next_fact_id()
            fact_file = self.facts_public_dir / f"{fact_id}.md"
            created_at = now_iso()
            econ_on, allowed = self._allowed_actions()

            header = (
                f"# 格里芬自由活动实录：{fact_id}\n\n"
                f"- **启动时间**：{created_at}\n"
                f"- **参与人形**：{'、'.join(norm_participants)}\n"
                f"- **计划轮次**：{req_rounds} 轮\n"
                f"- **活动引子**：{topic or '日常自由活动'}\n"
                f"- **经济模块**：{'已启用（支持 shop_buy / transfer）' if econ_on else '未启用（已自动隐藏经济动作）'}\n\n"
                "---\n"
            )
            ok, quota_or_err = self.mgr._guard_write(len(header.encode("utf-8")) + 512)
            if not ok:
                return quota_or_err

            self.facts_public_dir.mkdir(parents=True, exist_ok=True)
            self.mgr.reg.maybe_seal_dir(self.facts_public_dir, owner="格里芬后勤", tier="L1")
            fact_file.write_text(header, encoding="utf-8")
            self.mgr.reg.maybe_seal_doc(fact_file, immutable=False)

            session_data: Dict[str, Any] = {
                "fact_id": fact_id,
                "status": "active",
                "file_path": str(fact_file),
                "participants": norm_participants,
                "rounds_total": req_rounds,
                "current_round": 1,
                "topic": topic or "日常自由活动",
                "conversation_id": conversation_id,
                "created_at": created_at,
                "closed_at": None,
                "locations": locations,
                "addressed_to": {},
                "timeline": [],
                "interactions": [],
                "turn_count": 0,
            }
            self._save_session(fact_id, session_data)

            return {
                "ok": True,
                "fact_id": fact_id,
                "file_path": str(fact_file),
                "participants": norm_participants,
                "rounds_total": req_rounds,
                "locations": locations,
                "actor_profiles": actor_profiles,
                "economy_enabled": econ_on,
                "allowed_actions": allowed,
                "quota": quota_or_err,
            }

    def build_observation(self, fact_id: str, actor: str) -> Dict[str, Any]:
        """Generate a concise personal + world observation bundle for one actor turn."""
        with self._locked():
            sess = self._load_session(fact_id)
            if not sess:
                return {"ok": False, "error": "FACT_NOT_FOUND", "message": f"未找到自由活动会话: {fact_id}"}
            if sess.get("status") != "active":
                return {"ok": False, "error": "FACT_CLOSED", "message": f"自由活动会话 {fact_id} 已结束。"}

            actor_c = resolve_character_name(actor)
            info = self.mgr.ensure_home(actor_c)
            home_path = Path(info["home_path"])

            mailbox = self.mgr._read_jsonl(home_path / "lounge/mailbox.jsonl", limit=20)
            unread_mail = [m for m in mailbox if not m.get("read")][-5:]
            visitors = self.mgr._read_jsonl(home_path / "lounge/visitor_log.jsonl", limit=10)[-5:]
            gift_basket = self.mgr._list_dir_tree(home_path / "lounge/礼物篮")
            cafe_recent = self.mgr._read_jsonl(self.mgr.cafe_path, limit=5)[-3:]

            econ_on, allowed = self._allowed_actions()
            wallet_balance = None
            if econ_on:
                try:
                    from griffin_economy import GriffinEconomyManager

                    econ = GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                    ws = econ.wallet_summary(
                        owner=actor_c,
                        conversation_id=sess.get("conversation_id"),
                        include_history=False,
                    )
                    if ws.get("ok"):
                        wallet_balance = ws.get("balance")
                except Exception:
                    wallet_balance = None

            my_loc = sess["locations"].get(actor_c, f"{info['home_dir']}（客厅）")
            others_locations = {
                k: v for k, v in sess["locations"].items() if k != actor_c
            }
            same_location_peers = [
                k for k, v in others_locations.items() if v == my_loc
            ]
            pending_encounters = sess.get("addressed_to", {}).get(actor_c, [])

            # Recent non-private timeline events (last 8)
            recent_events = sess.get("timeline", [])[-8:]

            facilities_summary: List[Dict[str, Any]] = []
            if is_plugin_enabled("gfl-griffin-facilities"):
                try:
                    from griffin_facilities import FacilityManager

                    fm = FacilityManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                    flist = fm.list_facilities()
                    for f in flist.get("facilities", []):
                        facilities_summary.append(
                            {
                                "building_id": f.get("building_id"),
                                "name": f.get("name"),
                                "tier": f.get("tier"),
                                "facility_type": f.get("facility_type"),
                                "owner": f.get("owner"),
                                "operator": f.get("operator"),
                                "allow_doll_will": f.get("allow_doll_will"),
                            }
                        )
                except Exception:
                    facilities_summary = []

            return {
                "ok": True,
                "fact_id": fact_id,
                "actor": actor_c,
                "round_progress": {
                    "current_round": sess.get("current_round", 1),
                    "rounds_total": sess.get("rounds_total", 3),
                },
                "personal_state": {
                    "location": my_loc,
                    "unread_mail_count": len(unread_mail),
                    "unread_mail": unread_mail,
                    "recent_visitors": visitors,
                    "gift_basket_items": gift_basket.get("items", [])[-5:],
                    "wallet_balance": wallet_balance,
                },
                "world_state": {
                    "topic": sess.get("topic"),
                    "others_locations": others_locations,
                    "same_location_peers": same_location_peers,
                    "pending_encounters": pending_encounters,
                    "recent_timeline": recent_events,
                    "cafe_recent": cafe_recent,
                    "facilities": facilities_summary,
                },
                "economy_enabled": econ_on,
                "facilities_enabled": is_plugin_enabled("gfl-griffin-facilities"),
                "allowed_actions": allowed,
            }

    def commit_action(
        self,
        fact_id: str,
        actor: str,
        round_idx: int,
        narrative: str,
        action: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically validate & execute one actor's turn and append to FactYYYYMMDD-NN.md."""
        with self._locked():
            sess = self._load_session(fact_id)
            if not sess:
                return {"ok": False, "error": "FACT_NOT_FOUND", "message": f"未找到自由活动会话: {fact_id}"}
            if sess.get("status") != "active":
                return {"ok": False, "error": "FACT_CLOSED", "message": f"自由活动会话 {fact_id} 已结束。"}

            actor_c = resolve_character_name(actor)
            act = dict(action or {"type": "rest"})
            act_type = str(act.get("type") or "rest").strip().lower()
            econ_on, allowed = self._allowed_actions()
            cid = sess.get("conversation_id")

            if act_type in ECONOMY_ACTIONS and not econ_on:
                return {
                    "ok": False,
                    "error": "ECONOMY_MODULE_DISABLED",
                    "message": f"经济模块（gfl-griffin-economy）未启用，动作 `{act_type}` 不可用。",
                }
            if act_type in (*FACILITY_ACTIONS, *ECONOMY_FACILITY_ACTIONS) and not is_plugin_enabled("gfl-griffin-facilities"):
                return {
                    "ok": False,
                    "error": "FACILITIES_MODULE_DISABLED",
                    "message": f"设施模块（gfl-griffin-facilities）未启用，动作 `{act_type}` 不可用。",
                }
            if act_type in ECONOMY_FACILITY_ACTIONS and not econ_on:
                return {
                    "ok": False,
                    "error": "ECONOMY_MODULE_DISABLED",
                    "message": f"经济模块（gfl-griffin-economy）未启用，动作 `{act_type}` 不可用。",
                }
            if act_type not in allowed:
                return {
                    "ok": False,
                    "error": "INVALID_ACTION_TYPE",
                    "message": f"不支持的动作类型: {act_type!r}（允许: {allowed}）",
                }

            # Clear pending encounter notifications addressed to this actor once they act
            sess.setdefault("addressed_to", {}).pop(actor_c, None)

            actor_info = self.mgr.ensure_home(actor_c)
            new_location = sess["locations"].get(actor_c, f"{actor_info['home_dir']}（客厅）")
            exec_res: Dict[str, Any] = {"ok": True, "type": act_type}
            public_action_summary = ""
            interaction_target: Optional[str] = None
            interaction_kind: Optional[str] = None

            if act_type == "visit":
                host_raw = str(act.get("host") or act.get("target") or "").strip()
                if not host_raw:
                    return {"ok": False, "error": "MISSING_HOST", "message": "visit 动作缺少 host 参数。"}
                host_c = resolve_character_name(host_raw)
                host_info = self.mgr.ensure_home(host_c)
                new_location = f"{host_info['home_dir']}（客厅）"
                exec_res = self.mgr.visit(
                    visitor=actor_c,
                    host=host_c,
                    message=str(act.get("message") or ""),
                    channel=str(act.get("channel") or "guestbook"),
                    gift_name=str(act.get("gift_name") or ""),
                    gift_data=act.get("gift_data"),
                    conversation_id=cid,
                )
                if not exec_res.get("ok"):
                    return exec_res
                gift_desc = f" 并送出 `{act.get('gift_name')}`" if act.get("gift_name") else ""
                public_action_summary = f"前往 **{host_info['home_dir']}** 串门留言{gift_desc}"
                interaction_target = host_c
                interaction_kind = "visit_gift" if act.get("gift_name") else "visit"

            elif act_type == "public_post":
                board = str(act.get("board") or "cafe").strip().lower()
                if board not in ("cafe", "bulletin"):
                    board = "cafe"
                msg = str(act.get("message") or "").strip()
                if not msg:
                    return {"ok": False, "error": "EMPTY_MESSAGE", "message": "public_post 动作缺少 message 内容。"}
                new_location = "格里芬公共区/咖啡厅" if board == "cafe" else "格里芬公共区/公告栏"
                exec_res = self.mgr.public_board(
                    actor=actor_c,
                    action="post",
                    board=board,
                    message=msg,
                    conversation_id=cid,
                )
                if not exec_res.get("ok"):
                    return exec_res
                public_action_summary = f"在 **{new_location}** 发布动态：「{msg[:80]}」"

            elif act_type == "encounter":
                target_raw = str(act.get("target") or "").strip()
                if not target_raw:
                    return {"ok": False, "error": "MISSING_TARGET", "message": "encounter 动作缺少 target 参数。"}
                target_c = resolve_character_name(target_raw)
                target_loc = sess["locations"].get(target_c)
                if act.get("location"):
                    new_location = str(act["location"])
                elif target_loc:
                    new_location = target_loc
                msg = str(act.get("message") or "").strip()
                sess.setdefault("addressed_to", {}).setdefault(target_c, []).append(
                    {
                        "round": round_idx,
                        "from": actor_c,
                        "location": new_location,
                        "message": msg or (narrative or "")[:120],
                    }
                )
                exec_res = {
                    "ok": True,
                    "type": "encounter",
                    "target": target_c,
                    "location": new_location,
                    "addressed_to": target_c,
                }
                public_action_summary = f"在 **{new_location}** 与 **{target_c}** 偶遇并主动搭话"
                interaction_target = target_c
                interaction_kind = "encounter"

            elif act_type == "item_op":
                target_raw = str(act.get("target") or actor_c)
                op = str(act.get("op") or "list")
                exec_res = self.mgr.item_op(
                    actor=actor_c,
                    target=target_raw,
                    op=op,
                    zone=str(act.get("zone") or "locker"),
                    container=str(act.get("container") or ""),
                    item_name=str(act.get("item_name") or ""),
                    item_data=act.get("item_data"),
                    dest_zone=act.get("dest_zone"),
                    dest_container=act.get("dest_container"),
                    conversation_id=cid,
                )
                if not exec_res.get("ok"):
                    return exec_res
                target_c = resolve_character_name(target_raw)
                public_action_summary = f"整理物品（`{op}` @ {target_c}/{act.get('zone', 'locker')}/{act.get('container', '')}）"

            elif act_type == "write_private":
                area = str(act.get("area") or "diary").strip().lower()
                if area not in ("diary", "mind_notes"):
                    area = "diary"
                content = str(act.get("content") or "").strip()
                if not content:
                    return {"ok": False, "error": "EMPTY_CONTENT", "message": "write_private 动作缺少 content。"}
                new_location = f"{actor_info['home_dir']}（私人房间）"
                exec_res = self.mgr.write_home(
                    actor=actor_c,
                    area=area,
                    content=content,
                    conversation_id=cid,
                )
                if not exec_res.get("ok"):
                    return exec_res
                # PRIVACY GUARANTEE: never expose L3 private content in Fact transcript or timeline!
                public_action_summary = f"回到 **{actor_info['home_dir']}** 关上门写了一会儿私人记录（L3 隐私已隔离）"

            elif act_type == "shop_buy":
                from griffin_economy import GriffinEconomyManager

                item_id = str(act.get("item_id") or "").strip()
                if not item_id:
                    return {"ok": False, "error": "MISSING_ITEM_ID", "message": "shop_buy 动作缺少 item_id。"}
                qty = int(act.get("quantity", 1))
                gift_to = act.get("gift_to")
                new_location = "格里芬公共区/后勤商店"
                econ = GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                # Lock order: .fact.lock (held) -> .ledger.lock -> .registry.lock
                exec_res = econ.shop_buy(
                    buyer=actor_c,
                    item_id=item_id,
                    quantity=qty,
                    gift_to=gift_to,
                    conversation_id=cid,
                )
                if not exec_res.get("ok"):
                    return exec_res
                gift_txt = f"并赠予 **{exec_res['recipient']}**" if gift_to else ""
                public_action_summary = (
                    f"在 **格里芬公共区/后勤商店** 购买了「{exec_res['item_name']}」x{qty}"
                    f"（花费 {exec_res['total_cost']} {exec_res['currency']}）{gift_txt}"
                )
                if gift_to:
                    interaction_target = exec_res["recipient"]
                    interaction_kind = "shop_gift"

            elif act_type == "transfer":
                from griffin_economy import GriffinEconomyManager

                to_raw = str(act.get("to") or act.get("recipient") or "").strip()
                if not to_raw or act.get("amount") is None:
                    return {"ok": False, "error": "INVALID_TRANSFER", "message": "transfer 动作需要 to 和 amount。"}
                amount = int(act["amount"])
                memo = str(act.get("memo") or f"自由活动 {fact_id} 转账")
                econ = GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                # Lock order: .fact.lock (held) -> .ledger.lock -> .registry.lock
                exec_res = econ.transfer(
                    sender=actor_c,
                    recipient=to_raw,
                    amount=amount,
                    memo=memo,
                    conversation_id=cid,
                    _bypass_chat_mode=(cid is None),
                )
                if not exec_res.get("ok"):
                    return exec_res
                public_action_summary = (
                    f"向 **{exec_res['recipient']}** 转账 {exec_res['amount']} 采购币（备注：{exec_res['memo']}）"
                )
                interaction_target = exec_res["recipient"]
                interaction_kind = "transfer"

            elif act_type == "shop_sell":
                from griffin_facilities import FacilityManager

                building_ref = str(act.get("building_id") or act.get("facility") or "格里芬后勤双向交易所").strip()
                item_path = str(act.get("item_path") or "").strip()
                if not item_path:
                    return {"ok": False, "error": "MISSING_ITEM_PATH", "message": "shop_sell 动作缺少 item_path。"}
                fm = FacilityManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                exec_res = fm.use_infrastructure(
                    actor=actor_c,
                    building_ref=building_ref,
                    action="shop_sell",
                    params={"item_path": item_path, "memo": act.get("memo", "")},
                    conversation_id=cid,
                    _bypass_chat_mode=(cid is None),
                )
                if not exec_res.get("ok"):
                    return exec_res
                new_location = f"格里芬公共区/设施/{exec_res.get('facility_name', building_ref)}"
                public_action_summary = (
                    f"在 **{exec_res.get('facility_name', building_ref)}** 出售「{exec_res.get('item_name')}」"
                    f"（回收兑付 {exec_res.get('payout_amount')} {exec_res.get('currency', '采购币')}）"
                )

            elif act_type == "facility_use":
                from griffin_facilities import FacilityManager

                building_ref = str(act.get("building_id") or act.get("facility") or "").strip()
                sub_action = str(act.get("action") or act.get("sub_action") or "").strip()
                if not building_ref or not sub_action:
                    return {"ok": False, "error": "INVALID_FACILITY_USE", "message": "facility_use 动作需要 building_id 与 action。"}
                fm = FacilityManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
                exec_res = fm.use_infrastructure(
                    actor=actor_c,
                    building_ref=building_ref,
                    action=sub_action,
                    params=act.get("params") or {},
                    conversation_id=cid,
                    _bypass_chat_mode=(cid is None),
                )
                if not exec_res.get("ok"):
                    return exec_res
                new_location = f"格里芬公共区/设施/{exec_res.get('facility_name', building_ref)}"
                public_action_summary = (
                    f"在设施 **{exec_res.get('facility_name', building_ref)}** 执行 `{sub_action}`"
                )

            else:
                # rest
                if act.get("location"):
                    new_location = str(act["location"])
                else:
                    new_location = f"{actor_info['home_dir']}（客厅）"
                public_action_summary = f"在 **{new_location}** 休整片刻"

            sess["locations"][actor_c] = new_location
            sess["current_round"] = max(int(sess.get("current_round", 1)), int(round_idx))
            sess["turn_count"] = int(sess.get("turn_count", 0)) + 1

            ts_hms = datetime.now(TZ_SHANGHAI).strftime("%H:%M:%S")
            # For write_private, sanitize narrative if caller accidentally pasted secret content?
            # Narrative itself is actor's external third-person description; we never append act["content"].
            clean_narr = (narrative or "").strip()
            block = (
                f"\n### [R{round_idx} · {ts_hms}] {actor_c} @ {new_location}\n"
                f"{clean_narr}\n\n"
                f"> **[行动结算 · `{act_type}`]** {public_action_summary}\n"
            )
            ok_w, quota_or_err = self.mgr._guard_write(len(block.encode("utf-8")) + 128)
            if not ok_w:
                return quota_or_err

            fact_file = Path(sess["file_path"])
            with fact_file.open("a", encoding="utf-8") as f:
                f.write(block)
            self.mgr.reg.maybe_seal_doc(fact_file, immutable=False)

            sess["timeline"].append(
                {
                    "round": round_idx,
                    "ts": ts_hms,
                    "actor": actor_c,
                    "location": new_location,
                    "action_type": act_type,
                    "summary": public_action_summary,
                }
            )
            if interaction_target and interaction_target != actor_c:
                sess["interactions"].append(
                    {
                        "round": round_idx,
                        "from": actor_c,
                        "to": interaction_target,
                        "kind": interaction_kind or act_type,
                    }
                )
            self._save_session(fact_id, sess)

            return {
                "ok": True,
                "fact_id": fact_id,
                "round": round_idx,
                "actor": actor_c,
                "location": new_location,
                "action_type": act_type,
                "summary": public_action_summary,
                "exec_result": exec_res,
                "file_path": str(fact_file),
                "quota": quota_or_err,
            }

    def read_session(self, fact_id: str, tail_lines: int = 80) -> Dict[str, Any]:
        sess = self._load_session(fact_id)
        if not sess:
            return {"ok": False, "error": "FACT_NOT_FOUND", "message": f"未找到自由活动会话: {fact_id}"}
        fp = Path(sess["file_path"])
        text = fp.read_text(encoding="utf-8") if fp.is_file() else ""
        lines = text.splitlines()
        snippet = "\n".join(lines[-tail_lines:]) if tail_lines > 0 else text
        return {
            "ok": True,
            "session": sess,
            "total_lines": len(lines),
            "content": snippet,
        }

    def close_session(self, fact_id: str, summary_md: str = "") -> Dict[str, Any]:
        """Archive FactYYYYMMDD-NN.md as immutable, write participant session memories, update relations."""
        with self._locked():
            sess = self._load_session(fact_id)
            if not sess:
                return {"ok": False, "error": "FACT_NOT_FOUND", "message": f"未找到自由活动会话: {fact_id}"}
            if sess.get("status") == "closed":
                return {"ok": True, "fact_id": fact_id, "already_closed": True, "session": sess}

            closed_at = now_iso()
            participants: List[str] = list(sess.get("participants", []))
            fact_file = Path(sess["file_path"])
            auto_summary = summary_md.strip() or (
                f"参与自由活动 **{fact_id}**（主题：{sess.get('topic', '日常自由活动')}，"
                f"共完成 {sess.get('turn_count', 0)} 次自主行动）。"
            )

            closing_block = (
                f"\n---\n\n## 活动结束（{closed_at}）\n\n"
                f"- **总行动次数**：{sess.get('turn_count', 0)}\n"
                f"- **活动总结**：{auto_summary}\n"
            )
            ok_w, quota_or_err = self.mgr._guard_write(len(closing_block.encode("utf-8")) + 2048)
            if not ok_w:
                return quota_or_err

            with fact_file.open("a", encoding="utf-8") as f:
                f.write(closing_block)
            # Mark closed Fact transcript immutable
            self.mgr.reg.maybe_seal_doc(fact_file, immutable=True, allow_immutable_override=True)

            # 1) Write each participant's memory/sessions/<fact_id>.md and seal immutable
            archived_memories: List[str] = []
            for char in participants:
                info = self.mgr.ensure_home(char)
                sess_path = Path(info["home_path"]) / "memory/sessions" / f"{fact_id}.md"
                my_events = [
                    f"- R{ev['round']} @ {ev['location']}：{ev['summary']}"
                    for ev in sess.get("timeline", [])
                    if ev.get("actor") == char
                ]
                mem_body = (
                    f"# 自由活动纪要：{fact_id}\n\n"
                    f"- **时间**：{sess.get('created_at')} ~ {closed_at}\n"
                    f"- **主题**：{sess.get('topic', '日常自由活动')}\n"
                    f"- **同行活跃角色**：{'、'.join(p for p in participants if p != char) or '无'}\n"
                    f"- **完整实录**：`{fact_file}`\n\n"
                    f"## 本人行动回顾\n\n"
                    + ("\n".join(my_events) if my_events else "- 本场静心休整。")
                    + f"\n\n## 活动总结\n\n{auto_summary}\n"
                )
                sess_path.write_text(mem_body, encoding="utf-8")
                self.mgr.reg.maybe_seal_doc(sess_path, immutable=True, allow_immutable_override=True)
                archived_memories.append(str(sess_path))

            # 2) Update pairwise relations based on actual interactions
            updated_pairs: List[str] = []
            seen_pairs = set()
            for inter in sess.get("interactions", []):
                a = inter["from"]
                b = inter["to"]
                if a == b or b in ("指挥官", "格里芬后勤"):
                    continue
                pair_key = tuple(sorted((a, b)))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                delta = 2 if inter.get("kind") in ("visit_gift", "shop_gift", "transfer") else 1
                a_path = Path(self.mgr.ensure_home(a)["home_path"])
                b_path = Path(self.mgr.ensure_home(b)["home_path"])
                ev_txt = f"在自由活动 {fact_id} 中进行了互动（{inter.get('kind')}）"
                self.mgr._update_relation(a_path, b, trust_delta=delta, note_append=ev_txt)
                self.mgr._update_relation(b_path, a, trust_delta=delta, note_append=ev_txt)
                updated_pairs.append(f"{a} <-> {b}")

            sess["status"] = "closed"
            sess["closed_at"] = closed_at
            sess["summary"] = auto_summary
            self._save_session(fact_id, sess)

            return {
                "ok": True,
                "fact_id": fact_id,
                "file_path": str(fact_file),
                "closed_at": closed_at,
                "archived_memories": archived_memories,
                "updated_relation_pairs": updated_pairs,
                "quota": self.mgr.storage_status(),
            }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="格里芬自由活动 Fact CLI")
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--state", type=Path, default=None)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("start")
    p_st.add_argument("--participants", required=True, help="逗号分隔人形名")
    p_st.add_argument("--rounds", type=int, default=3)
    p_st.add_argument("--topic", default="")
    p_st.add_argument("--session", default=None)

    p_ob = sub.add_parser("observe")
    p_ob.add_argument("--fact", required=True)
    p_ob.add_argument("--actor", required=True)

    p_rd = sub.add_parser("read")
    p_rd.add_argument("--fact", required=True)
    p_rd.add_argument("--tail", type=int, default=80)

    p_cl = sub.add_parser("close")
    p_cl.add_argument("--fact", required=True)
    p_cl.add_argument("--summary", default="")

    args = p.parse_args(argv)
    fm = FactSessionManager(griffin_root=args.root, state_path=args.state)
    if args.cmd == "start":
        parts = [x.strip() for x in args.participants.split(",") if x.strip()]
        res = fm.start_session(parts, rounds=args.rounds, topic=args.topic, conversation_id=args.session)
    elif args.cmd == "observe":
        res = fm.build_observation(args.fact, args.actor)
    elif args.cmd == "read":
        res = fm.read_session(args.fact, tail_lines=args.tail)
    elif args.cmd == "close":
        res = fm.close_session(args.fact, summary_md=args.summary)
    else:
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
