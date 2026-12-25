#!/usr/bin/env python3
"""Automated tests for Genesis Sealing, RegistryManager, and Watchdog (Plan 3)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1]
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from griffin_economy import GriffinEconomyManager  # noqa: E402
from griffin_genesis_seal import run_genesis_seal  # noqa: E402
from griffin_home import GriffinHomeManager  # noqa: E402
from griffin_registry import RegistryManager  # noqa: E402
from griffin_watchdog import list_quarantine, purge_expired_quarantine, scan_once  # noqa: E402


class TestIntegrityWatchdog(unittest.TestCase):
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
                    "session_chat_modes": {"cid-int": True},
                    "griffin_root": str(self.root),
                    "watchdog_action": "quarantine",
                    "watchdog_quarantine_days": 7,
                    "watchdog_idle_seconds": 600,
                }
            ),
            encoding="utf-8",
        )
        self._old_disabled = os.environ.get("GFL_DISABLED_PLUGINS")
        self._old_enabled = os.environ.get("GFL_ENABLED_PLUGINS")
        os.environ["GFL_ENABLED_PLUGINS"] = "gfl-griffin-economy,gfl-griffin-integrity"
        os.environ.pop("GFL_DISABLED_PLUGINS", None)

        # Initialize a realistic Griffin base BEFORE genesis sealing (temporarily disable integrity hook)
        os.environ["GFL_DISABLED_PLUGINS"] = "gfl-griffin-integrity"
        self.mgr = GriffinHomeManager(griffin_root=self.root, state_path=self.state_path)
        self.mgr.init_base()
        self.econ = GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)
        self.econ.ensure_genesis()
        # Create an archived session memory
        self.mgr.write_session_summary("M4A1", "session-archived-01", "这是一段已归档的会话纪要。")
        os.environ.pop("GFL_DISABLED_PLUGINS", None)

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

    def test_genesis_seal_adversarial_cases_and_zero_false_positives(self):
        # 1) Genesis dry-run + apply
        dry = run_genesis_seal(self.root, apply=False)
        self.assertTrue(dry["ok"])
        self.assertGreater(dry["counts"]["dirs"], 10)
        self.assertGreater(dry["counts"]["objects"], 5)
        self.assertGreater(dry["counts"]["docs"], 10)
        self.assertGreaterEqual(dry["counts"]["docs_immutable"], 1)

        applied = run_genesis_seal(self.root, apply=True)
        self.assertTrue(applied["ok"])
        self.assertTrue((self.root / "_meta/registry/genesis_manifest.json").is_file())

        # Verify clean state -> 0 violations
        reg = RegistryManager(self.root)
        v0 = reg.verify_integrity()
        self.assertTrue(v0["ok"], v0)
        self.assertEqual(v0["violation_count"], 0)

        # 2) Legal MCP operations must produce ZERO false positives
        self.assertTrue(
            self.mgr.visit(
                visitor="UMP9",
                host="M4A1",
                message="来串门啦！",
                channel="guestbook",
                gift_name="手工曲奇.objct",
                gift_data={"description": "香脆曲奇"},
                conversation_id="cid-int",
            )["ok"]
        )
        self.assertTrue(
            self.mgr.item_op(
                actor="M4A1",
                target="M4A1",
                op="mkdir",
                zone="locker",
                container="新战术盒",
                conversation_id="cid-int",
            )["ok"]
        )
        self.assertTrue(
            self.mgr.write_home("M4A1", "diary", "今天一切正常。", conversation_id="cid-int")["ok"]
        )
        self.assertTrue(
            self.econ.transfer("指挥官", "M4A1", 25, "测试转账", conversation_id="cid-int")["ok"]
        )
        self.assertTrue(
            self.econ.shop_buy("M4A1", "black_coffee", 1, conversation_id="cid-int")["ok"]
        )

        clean_scan = scan_once(self.root, state_path=self.state_path)
        self.assertEqual(clean_scan["violation_count"], 0, clean_scan)

        # 3) Adversarial Case A: UNREGISTERED_DIR
        illegal_dir = self.root / "M4的家/lounge/违建储藏室"
        illegal_dir.mkdir(parents=True)
        (illegal_dir / "junk.txt").write_text("illegal", encoding="utf-8")

        # 4) Adversarial Case B: UNREGISTERED_FILE (wild .objct)
        wild_objct = self.root / "M4的家/lounge/礼物篮/手搓假宝剑.objct"
        wild_objct.write_text(json.dumps({"name": "手搓假宝剑"}), encoding="utf-8")

        # 5) Adversarial Case C: CLONE_DETECTED for .objct AND archived memory
        orig_objct = self.root / "M4的家/locker/战术装备箱/AR小队通讯器.objct"
        clone_objct = self.root / "AR15的家/lounge/礼物篮/克隆通讯器.objct"
        shutil.copy2(orig_objct, clone_objct)

        orig_mem = self.root / "M4的家/memory/sessions/session-archived-01.md"
        clone_mem = self.root / "AR15的家/memory/sessions/cloned-mem.md"
        shutil.copy2(orig_mem, clone_mem)

        # 6) Adversarial Case D: TAMPERED_SEAL for immutable archived memory
        orig_mem_backup = orig_mem.read_text(encoding="utf-8")
        orig_mem.write_text(orig_mem_backup + "\n[外部非法篡改]\n", encoding="utf-8")

        # Run watchdog scan-once in quarantine mode
        scan_res = scan_once(self.root, state_path=self.state_path, action="quarantine")
        codes = [v["code"] for v in scan_res["violations"]]
        self.assertIn("UNREGISTERED_DIR", codes, scan_res)
        self.assertIn("UNREGISTERED_FILE", codes, scan_res)
        self.assertGreaterEqual(codes.count("CLONE_DETECTED"), 2, scan_res)
        self.assertIn("TAMPERED_SEAL", codes, scan_res)

        # Verify illegal dir, wild file, and both clones were quarantined immediately
        self.assertFalse(illegal_dir.exists())
        self.assertFalse(wild_objct.exists())
        self.assertFalse(clone_objct.exists())
        self.assertFalse(clone_mem.exists())
        # Original .objct must remain intact!
        self.assertTrue(orig_objct.is_file())

        # Verify quarantine list & audit log recorded everything
        q_info = list_quarantine(self.root)
        self.assertGreaterEqual(q_info["batch_count"], 1)
        self.assertTrue((self.root / "_meta/watchdog_audit.jsonl").is_file())

        # Verify 7-day auto-purge works on old quarantine batches
        old_batch = self.root / "_meta/quarantine/20200101-000000"
        old_batch.mkdir(parents=True, exist_ok=True)
        (old_batch / "expired.txt").write_text("old", encoding="utf-8")
        purged = purge_expired_quarantine(self.root, quarantine_days=7)
        self.assertIn("20200101-000000", purged)
        self.assertFalse(old_batch.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
