#!/usr/bin/env python3
"""Comprehensive tests for Griffin .bud Facilities, Bidirectional Shop, Factory, and Model Tiering."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1]
PLUGINS_DIR = CORE_DIR.parent / "plugins"
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from fact_manager import FactSessionManager  # noqa: E402
from griffin_economy import TREASURY_ACCOUNT, GriffinEconomyManager  # noqa: E402
from griffin_facilities import FacilityManager  # noqa: E402
from griffin_genesis_seal import run_genesis_seal  # noqa: E402
from griffin_home import GriffinHomeManager  # noqa: E402
from griffin_registry import RegistryManager  # noqa: E402
from griffin_watchdog import scan_once  # noqa: E402
from low_tier_llm import generate_low_tier_text, summarize_clerical_record  # noqa: E402


class TestFacilitiesAndTiers(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "griffin"
        self.keys_dir = Path(self.td.name) / "keys"
        self.state_path = Path(self.td.name) / "state.json"
        self.state_path.write_text(
            json.dumps(
                {
                    "chat_mode": True,
                    "griffin_root": str(self.root),
                    "watchdog_action": "quarantine",
                    "model_tiers": {
                        "mind_chat": "inherit",
                        "mind_subagent": "Gemini Neon (Low)",
                        "low_tier_subagent": "flash_lite",
                        "low_tier_api": {"enabled": False, "provider": "openai_compatible"},
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.home = GriffinHomeManager(griffin_root=self.root, state_path=self.state_path, keys_dir=self.keys_dir)
        self.home.init_public_area()
        self.home.ensure_home("M4A1")
        self.home.ensure_home("M16A1")
        self.econ = GriffinEconomyManager(home_mgr=self.home, keys_dir=self.keys_dir)
        self.econ.ensure_genesis()
        # Genesis seal so registry & watchdog are active
        g_res = run_genesis_seal(griffin_root=self.root, apply=True)
        self.assertTrue(g_res["ok"])
        self.fm = FacilityManager(home_mgr=self.home, keys_dir=self.keys_dir)

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_bud_signing_clone_tamper_unregistered(self) -> None:
        build_res = self.fm.build_facility(
            actor="指挥官",
            name="格里芬后勤双向交易所",
            tier="infrastructure",
            facility_type="bidirectional_shop",
            owner="格里芬后勤",
            config={"default_buyback_rate": 0.65},
            conversation_id="cid-1",
        )
        self.assertTrue(build_res["ok"], build_res)
        bud_path = Path(build_res["file_path"])
        self.assertTrue(bud_path.is_file())

        # Clean scan passes
        reg = RegistryManager(griffin_root=self.root)
        ver = reg.verify_integrity()
        self.assertTrue(ver["ok"], ver)
        self.assertEqual(ver["scanned"]["buildings"], 1)
        self.assertEqual(ver["registered"]["buildings"], 1)

        # 1. Unregistered wild .bud -> UNREGISTERED_FILE & quarantined
        wild_bud = bud_path.parent / "黑市摊位.bud"
        wild_bud.write_text(json.dumps({"name": "黑市摊位", "tier": "infrastructure"}), encoding="utf-8")
        sc1 = scan_once(self.root, state_path=self.state_path)
        self.assertEqual(sc1["violation_count"], 1)
        self.assertEqual(sc1["violations"][0]["code"], "UNREGISTERED_FILE")
        self.assertEqual(sc1["violations"][0]["asset_type"], "bud")
        self.assertFalse(wild_bud.exists())

        # 2. Cloned .bud -> CLONE_DETECTED & quarantined
        clone_bud = bud_path.parent / "格里芬后勤双向交易所_克隆.bud"
        shutil.copy2(bud_path, clone_bud)
        sc2 = scan_once(self.root, state_path=self.state_path)
        self.assertEqual(sc2["violation_count"], 1)
        self.assertEqual(sc2["violations"][0]["code"], "CLONE_DETECTED")
        self.assertEqual(sc2["violations"][0]["asset_type"], "bud")
        self.assertFalse(clone_bud.exists())

        # 3. Tampered .bud -> TAMPERED_SEAL alert (preserved for evidence)
        bud_data = json.loads(bud_path.read_text(encoding="utf-8"))
        bud_data["allow_doll_will"] = True
        bud_path.write_text(json.dumps(bud_data, ensure_ascii=False, indent=2), encoding="utf-8")
        sc3 = scan_once(self.root, state_path=self.state_path)
        self.assertEqual(sc3["violation_count"], 1)
        self.assertEqual(sc3["violations"][0]["code"], "TAMPERED_SEAL")
        self.assertEqual(sc3["violations"][0]["asset_type"], "bud")
        self.assertTrue(bud_path.exists())

    def test_bidirectional_shop_buy_sell_rates_and_treasury_insufficient(self) -> None:
        shop_res = self.fm.build_facility(
            actor="指挥官",
            name="格里芬后勤双向交易所",
            tier="infrastructure",
            facility_type="bidirectional_shop",
            owner="格里芬后勤",
            config={"default_buyback_rate": 0.65},
            conversation_id="cid-1",
        )
        self.assertTrue(shop_res["ok"])
        bid = shop_res["building_id"]

        # Buy item worth 200 采购币 (festival_gift_box)
        buy_res = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_buy",
            params={"item_id": "festival_gift_box", "quantity": 1},
            conversation_id="cid-1",
        )
        self.assertTrue(buy_res["ok"], buy_res)
        item_path = Path(buy_res["item_path"])
        self.assertTrue(item_path.is_file())
        bal_after_buy = buy_res["buyer_balance"]

        # Sell at default 65% rate -> 200 * 0.65 = 130
        sell_res = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_sell",
            params={"item_path": str(item_path)},
            conversation_id="cid-1",
        )
        self.assertTrue(sell_res["ok"], sell_res)
        self.assertEqual(sell_res["payout_amount"], 130)
        self.assertEqual(sell_res["seller_balance"], bal_after_buy + 130)
        self.assertFalse(item_path.exists())

        # Doll cannot override infrastructure rate
        bad_rate = self.fm.set_buyback_rate("M4A1", bid, default_rate=0.95)
        self.assertFalse(bad_rate["ok"])
        self.assertEqual(bad_rate["error"], "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN")

        # Commander CAN set custom item rate (0.80)
        ok_rate = self.fm.set_buyback_rate("指挥官", bid, item_id="black_coffee", rate=0.80)
        self.assertTrue(ok_rate["ok"], ok_rate)

        # Buy black_coffee (price 15) and sell at 0.80 -> 12
        buy2 = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_buy",
            params={"item_id": "black_coffee", "quantity": 1},
            conversation_id="cid-1",
        )
        self.assertTrue(buy2["ok"])
        sell2 = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_sell",
            params={"item_path": buy2["item_path"]},
            conversation_id="cid-1",
        )
        self.assertTrue(sell2["ok"], sell2)
        self.assertEqual(sell2["payout_amount"], 12)
        self.assertEqual(sell2["buyback_quote"]["rate"], 0.80)

        # Strict treasury insufficient check (NO auto-mint!)
        buy3 = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_buy",
            params={"item_id": "strawberry_cake", "quantity": 1},
            conversation_id="cid-1",
        )
        self.assertTrue(buy3["ok"])
        cake_path = Path(buy3["item_path"])

        # Drain treasury to 5 采购币 by transferring to 指挥官
        t_bal = self.econ.wallet_summary(TREASURY_ACCOUNT, conversation_id="cid-1", include_history=False)["balance"]
        drain = self.econ.transfer(TREASURY_ACCOUNT, "指挥官", t_bal - 5, memo="测试抽干国库", conversation_id="cid-1")
        self.assertTrue(drain["ok"])

        # Now selling cake (45 * 0.65 = 29 > 5) MUST fail with TREASURY_INSUFFICIENT and keep cake intact
        sell3 = self.fm.use_infrastructure(
            actor="M4A1",
            building_ref=bid,
            action="shop_sell",
            params={"item_path": str(cake_path)},
            conversation_id="cid-1",
        )
        self.assertFalse(sell3["ok"])
        self.assertEqual(sell3["error"], "TREASURY_INSUFFICIENT")
        self.assertTrue(cake_path.is_file(), "Item must remain untouched when treasury is insufficient")

        # Verify chain & registry integrity still 100% pass
        self.assertTrue(self.econ.verify_chain(conversation_id="cid-1")["ok"])
        self.assertTrue(RegistryManager(griffin_root=self.root).verify_integrity()["ok"])

    def test_factory_produce_cooldown_daily_limit_and_doll_will_rejection(self) -> None:
        fac_res = self.fm.build_facility(
            actor="指挥官",
            name="格里芬自动化后勤工厂",
            tier="infrastructure",
            facility_type="factory",
            owner="格里芬后勤",
            config={
                "recipes": [
                    {
                        "recipe_id": "quick_kit",
                        "name": "便携整备包",
                        "inputs": [],
                        "fee_mny": 10,
                        "cooldown_sec": 0,
                        "daily_limit": 2,
                        "output_item": {"name": "便携整备包", "category": "gear", "estimated_value": 40, "tags": ["整备"]},
                    },
                    {
                        "recipe_id": "slow_box",
                        "name": "精密零件匣",
                        "inputs": [],
                        "fee_mny": 15,
                        "cooldown_sec": 60,
                        "daily_limit": 5,
                        "output_item": {"name": "精密零件匣", "category": "gear", "estimated_value": 60, "tags": ["零件"]},
                    },
                ]
            },
            conversation_id="cid-1",
        )
        self.assertTrue(fac_res["ok"])
        bid = fac_res["building_id"]

        # Daily limit = 2
        p1 = self.fm.use_infrastructure("M4A1", bid, "produce", {"recipe_id": "quick_kit"}, conversation_id="cid-1")
        p2 = self.fm.use_infrastructure("M4A1", bid, "produce", {"recipe_id": "quick_kit"}, conversation_id="cid-1")
        p3 = self.fm.use_infrastructure("M4A1", bid, "produce", {"recipe_id": "quick_kit"}, conversation_id="cid-1")
        self.assertTrue(p1["ok"])
        self.assertTrue(p2["ok"])
        self.assertFalse(p3["ok"])
        self.assertEqual(p3["error"], "DAILY_LIMIT_REACHED")
        self.assertTrue(Path(p1["output_item_path"]).is_file())

        # Cooldown = 60s
        s1 = self.fm.use_infrastructure("M4A1", bid, "produce", {"recipe_id": "slow_box"}, conversation_id="cid-1")
        s2 = self.fm.use_infrastructure("M4A1", bid, "produce", {"recipe_id": "slow_box"}, conversation_id="cid-1")
        self.assertTrue(s1["ok"])
        self.assertFalse(s2["ok"])
        self.assertEqual(s2["error"], "COOLDOWN_ACTIVE")

        # Infrastructure doll-will rejection
        rej1 = self.fm.use_infrastructure("M4A1", bid, "modify_rules", {}, conversation_id="cid-1")
        self.assertFalse(rej1["ok"])
        self.assertEqual(rej1["error"], "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN")

        rej2 = self.fm.commit_personalized_service("M4A1", bid, {"accepted": True}, conversation_id="cid-1")
        self.assertFalse(rej2["ok"])
        self.assertEqual(rej2["error"], "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN")

        # Doll cannot build infrastructure
        rej3 = self.fm.build_facility(
            actor="M4A1",
            name="私建工厂",
            tier="infrastructure",
            facility_type="factory",
            owner="M4A1",
            conversation_id="cid-1",
        )
        self.assertFalse(rej3["ok"])
        self.assertEqual(rej3["error"], "UNAUTHORIZED_BUILD")

    def test_personalized_facility_m16_liquor_shop(self) -> None:
        res = self.fm.build_facility(
            actor="指挥官",
            name="M16的酒商店",
            tier="personalized",
            facility_type="liquor_shop",
            owner="M16A1",
            operator="M16A1",
            config={
                "catalog": [
                    {
                        "item_id": "jack_daniels_reserve",
                        "name": "杰克丹尼陈酿",
                        "category": "liquor",
                        "price": 120,
                        "description": "M16A1 珍藏的经典田纳西威士忌。",
                        "tags": ["酒", "威士忌"],
                    }
                ]
            },
            conversation_id="cid-1",
        )
        self.assertTrue(res["ok"], res)
        bid = res["building_id"]
        self.assertTrue(res["allow_doll_will"])
        self.assertEqual(res["operator"], "M16A1")

        # M16A1 gives M4A1 a sister discount (80 instead of 120)
        svc = self.fm.commit_personalized_service(
            actor="M4A1",
            building_ref=bid,
            operator_decision={
                "accepted": True,
                "item_id": "jack_daniels_reserve",
                "price_mny": 80,
                "operator_note": "M4，少喝一点，留着庆功用。",
                "narrative": "*M16A1 笑着把酒瓶推过吧台。*",
            },
            conversation_id="cid-1",
        )
        self.assertTrue(svc["ok"], svc)
        self.assertTrue(svc["accepted"])
        self.assertEqual(svc["price_mny"], 80)
        self.assertTrue(Path(svc["item_path"]).is_file())

        # Declined service charges nothing
        dec = self.fm.commit_personalized_service(
            actor="M4A1",
            building_ref=bid,
            operator_decision={"accepted": False, "reason": "今晚打烊了"},
            conversation_id="cid-1",
        )
        self.assertTrue(dec["ok"])
        self.assertFalse(dec["accepted"])

        # Fact observation includes discovered .bud facilities
        fact_mgr = FactSessionManager(griffin_root=self.root, state_path=self.state_path, keys_dir=self.keys_dir)
        f_st = fact_mgr.start_session(["M4A1"], rounds=1, topic="逛设施", conversation_id="cid-1")
        self.assertTrue(f_st["ok"])
        self.assertIn("facility_use", f_st["allowed_actions"])
        self.assertIn("shop_sell", f_st["allowed_actions"])
        obs = fact_mgr.build_observation(f_st["fact_id"], "M4A1")
        self.assertTrue(obs["ok"])
        fac_names = [f["name"] for f in obs["world_state"]["facilities"]]
        self.assertIn("M16的酒商店", fac_names)

        self.assertTrue(RegistryManager(griffin_root=self.root).verify_integrity()["ok"])

    def test_facilities_mcp_server_handshake_and_tools(self) -> None:
        cand = PLUGINS_DIR / "optional" / "gfl-griffin-facilities/scripts/facilities_mcp_entry.py"
        if not cand.is_file():
            cand = PLUGINS_DIR / "gfl-griffin-facilities/scripts/facilities_mcp_entry.py"
        entry = str(cand)
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": {}},
        ]
        proc = subprocess.run(
            [sys.executable, entry],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resps = {r.get("id"): r for r in (json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()) if "id" in r}
        tools = {t["name"] for t in resps[2]["result"]["tools"]}
        self.assertEqual(
            tools,
            {
                "griffin_facility_list",
                "griffin_facility_build",
                "griffin_facility_use",
                "griffin_facility_sell",
                "griffin_facility_operate",
            },
        )

    def test_low_tier_llm_deterministic_fallback(self) -> None:
        res1 = generate_low_tier_text(
            "总结今日交易",
            fallback_text="确定性兜底输出",
            state_path=self.state_path,
        )
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["backend"], "deterministic_fallback")
        self.assertEqual(res1["fallback_reason"], "LOW_TIER_API_DISABLED")
        self.assertEqual(res1["text"], "确定性兜底输出")

        res2 = summarize_clerical_record(
            "工厂日报",
            ["便携整备包产出 2 件", "营收 20 采购币"],
            config_override={"enabled": True, "provider": "openai_compatible", "base_url": "http://127.0.0.1:9", "model": "test", "api_key_env": "NON_EXISTENT_GFL_KEY_XYZ"},
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["backend"], "deterministic_fallback")
        self.assertIn("MISSING_ENV_KEY", res2["fallback_reason"])
        self.assertIn("工厂日报", res2["text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
