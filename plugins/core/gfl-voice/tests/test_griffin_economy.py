#!/usr/bin/env python3
"""Unit tests for Griffin .mny (采购币) cryptocurrency-like economy & pure-Python RFC 8032 Ed25519."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ed25519_pure as ed25519  # noqa: E402
from gchat_manager import GchatRoomManager  # noqa: E402
from griffin_economy import (  # noqa: E402
    COMMANDER_ACCOUNT,
    CURRENCY_NAME,
    GENESIS_COMMANDER_AMOUNT,
    GENESIS_DOLL_AMOUNT,
    GENESIS_TREASURY_AMOUNT,
    TREASURY_ACCOUNT,
    GriffinEconomyManager,
)
from griffin_home import CORE_DOLLS, GriffinHomeManager  # noqa: E402


class TestEd25519RFC8032(unittest.TestCase):
    """Official RFC 8032 Section 7.1 Ed25519 test vectors."""

    def test_rfc8032_vector_1_empty_message(self) -> None:
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        expected_pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        msg = b""
        expected_sig = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        pub = ed25519.public_key_from_seed(seed)
        self.assertEqual(pub, expected_pub)
        sig = ed25519.sign(seed, msg)
        self.assertEqual(sig, expected_sig)
        self.assertTrue(ed25519.verify(pub, msg, sig))
        # Tampered message must fail
        self.assertFalse(ed25519.verify(pub, b"x", sig))
        # Tampered signature byte must fail
        bad_sig = bytearray(sig)
        bad_sig[0] ^= 0x01
        self.assertFalse(ed25519.verify(pub, msg, bytes(bad_sig)))

    def test_rfc8032_vector_2_one_byte(self) -> None:
        seed = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        expected_pub = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        msg = bytes.fromhex("72")
        expected_sig = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        pub = ed25519.public_key_from_seed(seed)
        self.assertEqual(pub, expected_pub)
        sig = ed25519.sign(seed, msg)
        self.assertEqual(sig, expected_sig)
        self.assertTrue(ed25519.verify(pub, msg, sig))

    def test_rfc8032_vector_3_two_bytes(self) -> None:
        seed = bytes.fromhex("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7")
        expected_pub = bytes.fromhex("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025")
        msg = bytes.fromhex("af82")
        expected_sig = bytes.fromhex(
            "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
            "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
        )
        pub = ed25519.public_key_from_seed(seed)
        self.assertEqual(pub, expected_pub)
        sig = ed25519.sign(seed, msg)
        self.assertEqual(sig, expected_sig)
        self.assertTrue(ed25519.verify(pub, msg, sig))

    def test_random_keypair_roundtrip(self) -> None:
        seed, pub = ed25519.generate_keypair()
        msg = "格里芬采购币 UTXO 交易测试".encode("utf-8")
        sig = ed25519.sign(seed, msg)
        self.assertTrue(ed25519.verify(pub, msg, sig))
        _, other_pub = ed25519.generate_keypair()
        self.assertFalse(ed25519.verify(other_pub, msg, sig))


class TestGriffinEconomy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.griffin_root = self.tmp_path / "格里芬"
        self.keys_dir = self.tmp_path / ".griffin_keys"
        self.state_path = self.tmp_path / "state.json"

        self.chat_cid = "conv-chat-001"
        self.work_cid = "conv-work-001"
        self.state_path.write_text(
            json.dumps(
                {
                    "chat_mode": False,
                    "session_chat_modes": {
                        self.chat_cid: True,
                        self.work_cid: False,
                    },
                    "griffin_root": str(self.griffin_root),
                    "griffin_max_gb": 5,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        self.home_mgr = GriffinHomeManager(
            griffin_root=self.griffin_root,
            state_path=self.state_path,
            keys_dir=self.keys_dir,
        )
        self.econ = GriffinEconomyManager(home_mgr=self.home_mgr, keys_dir=self.keys_dir)
        self.expected_genesis_supply = (
            GENESIS_TREASURY_AMOUNT
            + GENESIS_COMMANDER_AMOUNT
            + GENESIS_DOLL_AMOUNT * len(CORE_DOLLS)
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_genesis_keys_isolation_and_wallets(self) -> None:
        res = self.econ.ensure_genesis()
        self.assertTrue(res["ok"])
        self.assertFalse(res["already_initialized"])
        self.assertEqual(res["currency"], CURRENCY_NAME)
        self.assertEqual(res["total_supply"], self.expected_genesis_supply)

        # Idempotent second call
        res2 = self.econ.ensure_genesis()
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["already_initialized"])

        # Private keys isolated & chmod 0600
        self.assertTrue(self.econ.keys_path.is_file())
        mode = stat.S_IMODE(self.econ.keys_path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertNotIn(self.griffin_root.resolve(), self.econ.keys_path.resolve().parents)

        # Public keys ledger exists inside _meta/economy
        self.assertTrue(self.econ.public_keys_path.is_file())
        pubs = json.loads(self.econ.public_keys_path.read_text(encoding="utf-8"))
        self.assertIn(TREASURY_ACCOUNT, pubs["accounts"])
        self.assertIn(COMMANDER_ACCOUNT, pubs["accounts"])
        self.assertIn("UMP45", pubs["accounts"])

        # Commander wallet & core doll wallets contain valid .mny files
        cmd_mny = list((self.griffin_root / "指挥官办公室" / "wallet").glob("*.mny"))
        self.assertEqual(len(cmd_mny), 1)
        self.assertIn(CURRENCY_NAME, cmd_mny[0].name)

        u45_mny = list((self.griffin_root / "UMP45的家" / "wallet").glob("*.mny"))
        self.assertEqual(len(u45_mny), 1)
        v = self.econ.verify_mny(u45_mny[0])
        self.assertTrue(v["valid"])
        self.assertEqual(v["status"], "VALID")
        self.assertEqual(v["amount"], 500)

        # Chain verification passes
        vc = self.econ.verify_chain()
        self.assertTrue(vc["ok"])
        self.assertEqual(vc["total_supply"], self.expected_genesis_supply)

    def test_utxo_transfer_change_and_conservation(self) -> None:
        self.econ.ensure_genesis()
        u45_wallet = self.griffin_root / "UMP45的家" / "wallet"
        old_files = list(u45_wallet.glob("*.mny"))
        self.assertEqual(len(old_files), 1)
        old_file = old_files[0]

        tx = self.econ.transfer("UMP45", "UMP9", 120, memo="买咖啡和点心", conversation_id=self.chat_cid)
        self.assertTrue(tx["ok"])
        self.assertEqual(tx["amount"], 120)
        self.assertEqual(tx["change"], 380)
        self.assertEqual(tx["sender_balance"], 380)
        self.assertEqual(tx["recipient_balance"], 620)

        # Old .mny burned, change .mny created
        self.assertFalse(old_file.exists())
        new_u45_files = list(u45_wallet.glob("*.mny"))
        self.assertEqual(len(new_u45_files), 1)
        self.assertIn("_380采购币.mny", new_u45_files[0].name)

        # Recipient received .mny + mailbox + visitor_log
        u9_wallet = self.griffin_root / "UMP9的家" / "wallet"
        self.assertEqual(len(list(u9_wallet.glob("*.mny"))), 2)
        mb = (self.griffin_root / "UMP9的家" / "lounge/mailbox.jsonl").read_text(encoding="utf-8")
        self.assertIn("120 采购币", mb)
        vl = (self.griffin_root / "UMP9的家" / "lounge/visitor_log.jsonl").read_text(encoding="utf-8")
        self.assertIn("transfer_received", vl)

        # Total supply conserved
        vc = self.econ.verify_chain()
        self.assertTrue(vc["ok"])
        self.assertEqual(vc["total_supply"], self.expected_genesis_supply)

    def test_triple_anti_counterfeit_and_chain_tamper(self) -> None:
        self.econ.ensure_genesis()
        u45_wallet = self.griffin_root / "UMP45的家" / "wallet"
        real_note = list(u45_wallet.glob("*.mny"))[0]

        # 1) 0-byte counterfeit file (like 很多钱.objct)
        fake_zero = self.griffin_root / "UMP45的家" / "locker/加密终端箱/很多钱.objct"
        fake_zero.parent.mkdir(parents=True, exist_ok=True)
        fake_zero.write_bytes(b"")
        r_zero = self.econ.verify_mny(fake_zero)
        self.assertFalse(r_zero["valid"])
        self.assertEqual(r_zero["status"], "COUNTERFEIT")

        # 2) Tampered amount on a real .mny -> TAMPERED_SIGNATURE
        tampered_path = self.tmp_path / "tampered.mny"
        data = json.loads(real_note.read_text(encoding="utf-8"))
        data["amount"] = 999999
        tampered_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        r_tamper = self.econ.verify_mny(tampered_path)
        self.assertFalse(r_tamper["valid"])
        self.assertEqual(r_tamper["status"], "TAMPERED_SIGNATURE")

        # 3) Owner mismatch: copy UMP45's real note into HK416's wallet
        hk_stolen = self.griffin_root / "HK416的家" / "wallet" / real_note.name
        shutil.copy2(real_note, hk_stolen)
        r_owner = self.econ.verify_mny(hk_stolen)
        self.assertFalse(r_owner["valid"])
        self.assertEqual(r_owner["status"], "OWNER_MISMATCH")
        hk_stolen.unlink()

        # 4) Double spend: backup real_note, spend it, then verify backup -> DOUBLE_SPEND
        backup_spent = self.tmp_path / "spent_backup.mny"
        shutil.copy2(real_note, backup_spent)
        tx = self.econ.transfer("UMP45", "M4A1", 100, memo="测试双花", conversation_id=self.chat_cid)
        self.assertTrue(tx["ok"])
        r_double = self.econ.verify_mny(backup_spent)
        self.assertFalse(r_double["valid"])
        self.assertEqual(r_double["status"], "DOUBLE_SPEND")

        # 5) Rebuild UTXO state works when chain is intact
        self.econ.state_file_path.unlink()
        rb = self.econ.rebuild_utxo_state()
        self.assertTrue(rb["ok"])
        self.assertTrue(rb["rebuilt"])

        # 6) Tamper chain.jsonl block 1 -> CHAIN_INTEGRITY_BROKEN at height 1
        lines = self.econ.chain_path.read_text(encoding="utf-8").splitlines()
        blk1 = json.loads(lines[1])
        blk1["tx"]["tx_core"]["amount"] = 99999
        lines[1] = json.dumps(blk1, ensure_ascii=False)
        self.econ.chain_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        vc = self.econ.verify_chain()
        self.assertFalse(vc["ok"])
        self.assertEqual(vc["status"], "CHAIN_INTEGRITY_BROKEN")
        self.assertEqual(vc["broken_height"], 1)

    def test_consolidate_small_notes(self) -> None:
        self.econ.ensure_genesis()
        for i in range(3):
            r = self.econ.transfer("指挥官", "UMP45", 10 + i, memo=f"零钱{i}", conversation_id=self.chat_cid)
            self.assertTrue(r["ok"])
        w_before = self.econ.wallet_summary("UMP45", conversation_id=self.chat_cid)
        self.assertEqual(w_before["utxo_count"], 4)
        self.assertEqual(w_before["balance"], 533)

        c = self.econ.consolidate("UMP45", conversation_id=self.chat_cid)
        self.assertTrue(c["ok"])
        self.assertTrue(c["consolidated"])
        self.assertEqual(c["utxo_count"], 1)
        self.assertEqual(c["balance"], 533)

        w_after = self.econ.wallet_summary("UMP45", conversation_id=self.chat_cid)
        self.assertEqual(w_after["utxo_count"], 1)
        self.assertEqual(w_after["balance"], 533)
        self.assertEqual(w_after["anomalies"], [])

    def test_shop_buy_and_gift(self) -> None:
        self.econ.ensure_genesis()
        catalog = self.econ.shop_list(conversation_id=self.chat_cid)
        self.assertTrue(catalog["ok"])
        self.assertGreaterEqual(len(catalog["items"]), 8)

        # Self purchase by UMP45
        buy = self.econ.shop_buy("UMP45", "black_coffee", quantity=2, conversation_id=self.chat_cid)
        self.assertTrue(buy["ok"])
        self.assertEqual(buy["total_cost"], 30)
        self.assertEqual(buy["buyer_balance"], 470)
        self.assertEqual(buy["treasury_balance"], GENESIS_TREASURY_AMOUNT + 30)
        self.assertTrue(Path(buy["item_path"]).is_file())
        self.assertTrue(buy["item_path"].endswith(".objct"))

        # Gift purchase by Commander to G11
        gift = self.econ.shop_buy("指挥官", "energy_drink", quantity=1, gift_to="G11", conversation_id=self.chat_cid)
        self.assertTrue(gift["ok"])
        self.assertIn("lounge/礼物篮", gift["item_path"])
        self.assertTrue(Path(gift["item_path"]).is_file())
        self.assertTrue(self.econ.verify_chain()["ok"])

    def test_mint_authorization(self) -> None:
        self.econ.ensure_genesis()
        denied = self.econ.mint_or_budget("UMP45", "UMP45", 1000, memo="越权拨款", conversation_id=self.chat_cid)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "UNAUTHORIZED_MINT")

        ok = self.econ.mint_or_budget("指挥官", "UMP45", 200, memo="任务奖金", conversation_id=self.chat_cid)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["recipient_balance"], 700)

    def test_gchat_atomic_transfer_and_insufficient_funds(self) -> None:
        self.econ.ensure_genesis()
        gm = GchatRoomManager(griffin_root=self.griffin_root, state_path=self.state_path, keys_dir=self.keys_dir)
        started = gm.start_room("咖啡厅", ["UMP45", "UMP9"], topic="喝咖啡AA", conversation_id=self.chat_cid)
        self.assertTrue(started["ok"])
        rid = started["room_id"]

        # Valid transfer in Gchat
        ap = gm.append_turn(
            rid,
            "UMP45",
            "*她把终端推过去。* 咖啡钱转你了，9。",
            transfer={"to": "UMP9", "amount": 50, "memo": "咖啡厅AA"},
        )
        self.assertTrue(ap["ok"])
        self.assertIsNotNone(ap["transfer"])
        room_text = Path(started["file_path"]).read_text(encoding="utf-8")
        self.assertIn("*[资金流转]*", room_text)
        self.assertIn("50 采购币", room_text)

        # Insufficient funds blocks turn cleanly
        bad = gm.append_turn(
            rid,
            "UMP45",
            "给你转一百万！",
            transfer={"to": "UMP9", "amount": 1_000_000, "memo": "吹牛"},
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "INSUFFICIENT_FUNDS")
        room_text2 = Path(started["file_path"]).read_text(encoding="utf-8")
        self.assertNotIn("给你转一百万", room_text2)

    def test_mode_isolation_work_reward_and_l3_wallet(self) -> None:
        self.econ.ensure_genesis()

        # Non-chat mode blocked on wallet / transfer / shop / verify
        w_blk = self.econ.wallet_summary("UMP45", conversation_id=self.work_cid)
        self.assertFalse(w_blk["ok"])
        self.assertEqual(w_blk["error"], "NON_CHAT_MODE_READ_FORBIDDEN")

        t_blk = self.econ.transfer("指挥官", "UMP45", 10, conversation_id=self.work_cid)
        self.assertFalse(t_blk["ok"])
        self.assertEqual(t_blk["error"], "NON_CHAT_MODE_READ_FORBIDDEN")

        # Work-mode one-way write_session_summary does NOT auto-issue salary (all payouts are manual by Commander)
        s_res = self.home_mgr.write_session_summary(
            character="UMP45",
            conversation_id=self.work_cid,
            summary_md="完成了加密模块重构。",
            title="工程总结",
        )
        self.assertTrue(s_res["ok"])
        self.assertEqual(s_res["mode"], "non_chat_write_only")
        self.assertIsNone(s_res["work_reward"])

        # Verify in Chat mode that Commander and UMP45 balances remain unchanged after write_session_summary
        cmd_w = self.econ.wallet_summary("指挥官", conversation_id=self.chat_cid)
        u45_w = self.econ.wallet_summary("UMP45", conversation_id=self.chat_cid)
        self.assertEqual(cmd_w["balance"], GENESIS_COMMANDER_AMOUNT)
        self.assertEqual(u45_w["balance"], GENESIS_DOLL_AMOUNT)

        # Manual transfer and mint_or_budget by Commander work normally in Chat mode
        manual_tx = self.econ.transfer("指挥官", "UMP45", 100, memo="指挥官手动签发津贴", conversation_id=self.chat_cid)
        self.assertTrue(manual_tx["ok"])
        self.assertEqual(manual_tx["sender_balance"], GENESIS_COMMANDER_AMOUNT - 100)
        self.assertEqual(manual_tx["recipient_balance"], GENESIS_DOLL_AMOUNT + 100)

        manual_mint = self.econ.mint_or_budget("指挥官", "UMP45", 50, memo="指挥官手动拨款", conversation_id=self.chat_cid)
        self.assertTrue(manual_mint["ok"])
        self.assertEqual(manual_mint["recipient_balance"], GENESIS_DOLL_AMOUNT + 150)

        # L3 wallet protection in GriffinHomeManager.read_home
        intrude = self.home_mgr.read_home("UMP9", "UMP45", area="wallet", conversation_id=self.chat_cid)
        self.assertFalse(intrude["ok"])
        self.assertEqual(intrude["error"], "ACCESS_DENIED")

    def test_multithreaded_concurrent_transfers(self) -> None:
        self.econ.ensure_genesis()
        recipients = ["M4A1", "AR15", "M4 SOPMOD II", "M16A1", "RO635", "UMP45", "UMP9", "HK416"]
        errors = []
        results = []
        lock = threading.Lock()

        def worker(target: str) -> None:
            r = self.econ.transfer("指挥官", target, 100, memo=f"并发发薪->{target}", conversation_id=self.chat_cid)
            with lock:
                if r.get("ok"):
                    results.append(r)
                else:
                    errors.append(r)

        threads = [threading.Thread(target=worker, args=(r,)) for r in recipients]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), len(recipients))

        cmd_w = self.econ.wallet_summary("指挥官", conversation_id=self.chat_cid)
        self.assertEqual(cmd_w["balance"], GENESIS_COMMANDER_AMOUNT - 100 * len(recipients))
        vc = self.econ.verify_chain()
        self.assertTrue(vc["ok"])
        self.assertEqual(vc["total_supply"], self.expected_genesis_supply)


if __name__ == "__main__":
    unittest.main()
