#!/usr/bin/env python3
"""Automated unit & integration tests for FactSessionManager (Plan 2)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1]
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from fact_manager import FactSessionManager  # noqa: E402
from griffin_economy import GriffinEconomyManager  # noqa: E402


class TestFactManager(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.root = self.tmp / "griffin"
        self.keys_dir = self.tmp / "keys"
        self.state_path = self.tmp / "state.json"
        self.state_path.write_text(
            json.dumps(
                {
                    "chat_mode": True,
                    "session_chat_modes": {"cid-fact": True},
                    "griffin_root": str(self.root),
                    "fact_default_rounds": 3,
                    "fact_max_rounds": 8,
                }
            ),
            encoding="utf-8",
        )
        self._old_disabled = os.environ.get("GFL_DISABLED_PLUGINS")
        self._old_enabled = os.environ.get("GFL_ENABLED_PLUGINS")
        os.environ["GFL_DISABLED_PLUGINS"] = "gfl-griffin-integrity"
        os.environ["GFL_ENABLED_PLUGINS"] = "gfl-griffin-economy"

    def tearDown(self):
        if self._old_disabled is None:
            os.environ.pop("GFL_DISABLED_PLUGINS", None)
        else:
            os.environ["GFL_DISABLED_PLUGINS"] = self._old_disabled
        if self._old_enabled is None:
            os.environ.pop("GFL_ENABLED_PLUGINS", None)
        else:
            os.environ["GFL_ENABLED_PLUGINS"] = self._old_enabled
        self._td.cleanup()

    def test_full_fact_lifecycle_and_l3_privacy(self):
        fm = FactSessionManager(
            griffin_root=self.root,
            state_path=self.state_path,
            keys_dir=self.keys_dir,
        )
        # Seed economy wallets for participants
        econ = GriffinEconomyManager(home_mgr=fm.mgr, keys_dir=self.keys_dir)
        econ.ensure_genesis()

        start_res = fm.start_session(
            participants=["M4", "AR15", "SOP2"],
            rounds=3,
            topic="休整日下午自由活动",
            conversation_id="cid-fact",
        )
        self.assertTrue(start_res["ok"], start_res)
        self.assertTrue(start_res["economy_enabled"])
        self.assertIn("shop_buy", start_res["allowed_actions"])
        self.assertIn("transfer", start_res["allowed_actions"])
        fid = start_res["fact_id"]
        fact_file = Path(start_res["file_path"])
        self.assertTrue(fact_file.is_file())

        # Observation for M4A1
        obs = fm.build_observation(fid, "M4A1")
        self.assertTrue(obs["ok"])
        self.assertEqual(obs["personal_state"]["wallet_balance"], 500)

        # Round 1: M4A1 visits unmentioned character M16A1 (without spawning M16A1 subagent)
        r1_m4 = fm.commit_action(
            fid,
            "M4A1",
            1,
            "*她拿着刚泡好的茶走向走廊尽头，轻轻敲了敲 M16A1 的门。*",
            {
                "type": "visit",
                "host": "M16A1",
                "channel": "mailbox",
                "message": "M16 姐，晚点一起去咖啡厅坐坐吗？",
                "gift_name": "红茶茶包.objct",
                "gift_data": {"description": "温润的伯爵红茶包"},
            },
        )
        self.assertTrue(r1_m4["ok"], r1_m4)
        self.assertTrue((self.root / "M16A1的家/lounge/礼物篮/红茶茶包.objct").is_file())

        # Round 1: AR15 posts to cafe
        r1_ar15 = fm.commit_action(
            fid,
            "AR15",
            1,
            "*她推开咖啡厅的门，在靠窗的位置点了一杯黑咖啡。*",
            {"type": "public_post", "board": "cafe", "message": "今天的咖啡厅难得安静。"},
        )
        self.assertTrue(r1_ar15["ok"], r1_ar15)
        self.assertEqual(r1_ar15["location"], "格里芬公共区/咖啡厅")

        # Round 1: SOP2 encounters AR15 at cafe
        r1_sop2 = fm.commit_action(
            fid,
            "M4 SOPMOD II",
            1,
            "*她一眼瞥见窗边的 AR15，立刻小跑着凑了过去。*",
            {"type": "encounter", "target": "AR15", "message": "AR15！你也在这里喝咖啡呀！"},
        )
        self.assertTrue(r1_sop2["ok"], r1_sop2)
        self.assertEqual(r1_sop2["location"], "格里芬公共区/咖啡厅")

        # AR15 should now see pending_encounters from SOP2
        obs_ar15 = fm.build_observation(fid, "AR15")
        self.assertEqual(len(obs_ar15["world_state"]["pending_encounters"]), 1)
        self.assertEqual(obs_ar15["world_state"]["pending_encounters"][0]["from"], "M4 SOPMOD II")

        # Round 2: M4A1 writes L3 private diary — secret text must NEVER leak into FactYYYYMMDD-NN.md
        secret_text = "TOP_SECRET_L3_DIARY_ENTRY_9981"
        r2_m4 = fm.commit_action(
            fid,
            "M4A1",
            2,
            "*她回到自己房间，轻轻带上门，在书桌前坐了一会儿。*",
            {"type": "write_private", "area": "diary", "content": secret_text},
        )
        self.assertTrue(r2_m4["ok"], r2_m4)
        diary_txt = (self.root / "M4的家/private/diary.md").read_text(encoding="utf-8")
        self.assertIn(secret_text, diary_txt)
        fact_txt = fact_file.read_text(encoding="utf-8")
        self.assertNotIn(secret_text, fact_txt)

        # Round 2: SOP2 does item_op in own locker
        r2_sop2 = fm.commit_action(
            fid,
            "M4 SOPMOD II",
            2,
            "*她把刚擦亮的铁血零件放回宝藏收集箱。*",
            {
                "type": "item_op",
                "target": "M4 SOPMOD II",
                "op": "put",
                "zone": "locker",
                "container": "宝藏收集箱",
                "item_name": "闪亮螺丝.objct",
                "item_data": {"description": "擦得发亮的金属螺丝"},
            },
        )
        self.assertTrue(r2_sop2["ok"], r2_sop2)

        # Round 2: AR15 buys coffee at logistics shop (lock order .fact.lock -> .ledger.lock)
        r2_ar15 = fm.commit_action(
            fid,
            "AR15",
            2,
            "*她顺路去了趟后勤商店，买了一杯现磨黑咖啡。*",
            {"type": "shop_buy", "item_id": "black_coffee", "quantity": 1, "gift_to": "M4A1"},
        )
        self.assertTrue(r2_ar15["ok"], r2_ar15)
        self.assertEqual(r2_ar15["exec_result"]["buyer_balance"], 485)

        # Round 3: rest
        r3_m4 = fm.commit_action(
            fid,
            "M4A1",
            3,
            "*她整理好桌面，准备迎接晚间的战术复盘。*",
            {"type": "rest"},
        )
        self.assertTrue(r3_m4["ok"], r3_m4)

        # Close session -> archives memories & updates relations
        close_res = fm.close_session(fid, summary_md="大家度过了一个充实的下午。")
        self.assertTrue(close_res["ok"], close_res)
        self.assertEqual(len(close_res["archived_memories"]), 3)
        for p in close_res["archived_memories"]:
            self.assertTrue(Path(p).is_file())
        self.assertTrue(len(close_res["updated_relation_pairs"]) >= 2)

        # Verify L3 secret still not in closed transcript or archived memories
        self.assertNotIn(secret_text, fact_file.read_text(encoding="utf-8"))
        for p in close_res["archived_memories"]:
            self.assertNotIn(secret_text, Path(p).read_text(encoding="utf-8"))

    def test_economy_disabled_omits_and_rejects_economy_actions(self):
        os.environ["GFL_DISABLED_PLUGINS"] = "gfl-griffin-economy,gfl-griffin-integrity"
        os.environ.pop("GFL_ENABLED_PLUGINS", None)

        fm = FactSessionManager(griffin_root=self.root, state_path=self.state_path)
        st = fm.start_session(["M4A1"], rounds=2, topic="测试无经济模式", conversation_id="cid-fact")
        self.assertTrue(st["ok"])
        self.assertFalse(st["economy_enabled"])
        self.assertNotIn("shop_buy", st["allowed_actions"])
        self.assertNotIn("transfer", st["allowed_actions"])

        obs = fm.build_observation(st["fact_id"], "M4A1")
        self.assertNotIn("shop_buy", obs["allowed_actions"])
        self.assertNotIn("transfer", obs["allowed_actions"])

        res_shop = fm.commit_action(
            st["fact_id"],
            "M4A1",
            1,
            "*尝试购物*",
            {"type": "shop_buy", "item_id": "black_coffee", "quantity": 1},
        )
        self.assertFalse(res_shop["ok"])
        self.assertEqual(res_shop["error"], "ECONOMY_MODULE_DISABLED")

        res_tx = fm.commit_action(
            st["fact_id"],
            "M4A1",
            1,
            "*尝试转账*",
            {"type": "transfer", "to": "AR15", "amount": 10},
        )
        self.assertFalse(res_tx["ok"])
        self.assertEqual(res_tx["error"], "ECONOMY_MODULE_DISABLED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
