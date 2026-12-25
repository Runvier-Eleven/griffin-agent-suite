#!/usr/bin/env python3
"""Automated verification for the 8-plugin modular split and 7 MCP servers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1]
PLUGINS_DIR = CORE_DIR.parent / "plugins"
KB_SERVICE_DIR = CORE_DIR.parent / "data-pipeline" / "kb_service"
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import active_capabilities, is_plugin_enabled  # noqa: E402
from gchat_manager import GchatRoomManager  # noqa: E402
from griffin_home import GriffinHomeManager  # noqa: E402


def _plugin_dir(name: str) -> Path:
    for sub in ("core", "optional", ""):
        cand = (PLUGINS_DIR / sub / name) if sub else (PLUGINS_DIR / name)
        if cand.is_dir():
            return cand
    return PLUGINS_DIR / name


EXPECTED_SERVERS = {
    "gfl-kb": {
        "python": os.environ.get("GFL_KB_PYTHON") or sys.executable,
        "entry": str(_plugin_dir("gfl-kb") / "scripts/kb_mcp_entry.py"),
        "tools": {
            "search_gfl_lore",
            "get_character_memory",
            "get_character_quotes",
            "get_scene_text",
            "list_rp_characters",
            "load_character_card",
            "match_worldbook",
            "set_gpu_kb_mode",
        },
    },
    "gfl-griffin-home": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-griffin-home") / "scripts/home_mcp_entry.py"),
        "tools": {
            "griffin_status",
            "griffin_write_session_summary",
            "griffin_read_home",
            "griffin_write_home",
            "griffin_item",
            "griffin_visit",
            "griffin_public_board",
            "griffin_free_roam",
        },
    },
    "gfl-griffin-economy": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-griffin-economy") / "scripts/economy_mcp_entry.py"),
        "tools": {
            "griffin_wallet",
            "griffin_transfer",
            "griffin_verify_mny",
            "griffin_shop",
            "griffin_mint",
        },
    },
    "gfl-gchat": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-gchat") / "scripts/gchat_mcp_entry.py"),
        "tools": {
            "griffin_gchat_start",
            "griffin_gchat_append",
            "griffin_gchat_read",
            "griffin_gchat_close",
        },
    },
    "gfl-fact": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-fact") / "scripts/fact_mcp_entry.py"),
        "tools": {
            "griffin_fact_start",
            "griffin_fact_observe",
            "griffin_fact_commit",
            "griffin_fact_read",
            "griffin_fact_close",
        },
    },
    "gfl-griffin-integrity": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-griffin-integrity") / "scripts/integrity_mcp_entry.py"),
        "tools": {
            "griffin_verify_integrity",
            "griffin_watchdog_status",
            "griffin_quarantine_list",
            "griffin_issue_deed",
        },
    },
    "gfl-griffin-facilities": {
        "python": sys.executable,
        "entry": str(_plugin_dir("gfl-griffin-facilities") / "scripts/facilities_mcp_entry.py"),
        "tools": {
            "griffin_facility_list",
            "griffin_facility_build",
            "griffin_facility_use",
            "griffin_facility_sell",
            "griffin_facility_operate",
        },
    },
}


def _mcp_handshake_and_list(python_bin: str, entry_script: str) -> set[str]:
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": {}},
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
    env = dict(os.environ)
    env["GFL_CORE_DIR"] = str(CORE_DIR)
    env["GFL_KB_SERVICE_DIR"] = str(KB_SERVICE_DIR)
    proc = subprocess.run(
        [python_bin, entry_script],
        input=stdin_payload,
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    if proc.returncode != 0:
        raise AssertionError(f"MCP server {entry_script} failed (rc={proc.returncode}): {proc.stderr}")
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {r.get("id"): r for r in responses if "id" in r}
    assert 1 in by_id and "result" in by_id[1], f"Missing initialize result: {responses}"
    assert 2 in by_id and "result" in by_id[2], f"Missing tools/list result: {responses}"
    tools = by_id[2]["result"]["tools"]
    return {t["name"] for t in tools}


class TestMCPSplit(unittest.TestCase):
    def test_all_six_mcp_servers_expose_exact_tools(self):
        for server_name, spec in EXPECTED_SERVERS.items():
            with self.subTest(server=server_name):
                actual = _mcp_handshake_and_list(spec["python"], spec["entry"])
                self.assertEqual(actual, spec["tools"], f"Tool mismatch for {server_name}")

    def test_gfl_voice_has_zero_mcp(self):
        voice_dir = _plugin_dir("gfl-voice")
        self.assertFalse((voice_dir / "mcp_config.json").exists())
        self.assertFalse((voice_dir / "scripts/voice_kb_mcp.py").exists())
        self.assertFalse((voice_dir / "agents/gfl-gchat-actor.md").exists())

    def test_local_enabled_vs_distribution_defaults(self):
        # Distribution defaults in plugin.json
        for name, exp_disabled in [
            ("gfl-voice", False),
            ("gfl-griffin-home", False),
            ("gfl-kb", True),
            ("gfl-griffin-economy", True),
            ("gfl-gchat", True),
            ("gfl-fact", True),
            ("gfl-griffin-integrity", True),
            ("gfl-griffin-facilities", True),
        ]:
            manifest = json.loads((_plugin_dir(name) / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(bool(manifest.get("disabled", False)), exp_disabled, f"manifest disabled mismatch for {name}")

        # Hermetic verification with temporary config.json enabling all 8 plugins
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "plugins": {
                            name: {"enabled": True}
                            for name in [
                                "gfl-voice",
                                "gfl-griffin-home",
                                "gfl-kb",
                                "gfl-griffin-economy",
                                "gfl-gchat",
                                "gfl-fact",
                                "gfl-griffin-integrity",
                                "gfl-griffin-facilities",
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            caps = active_capabilities(config_path=cfg_path, plugins_dir=PLUGINS_DIR)
            self.assertTrue(all(caps.values()), f"Expected all 8 enabled via config.json, got: {caps}")

    def test_economy_disabled_graceful_degradation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "griffin"
            state_path = Path(td) / "state.json"
            state_path.write_text(json.dumps({"chat_mode": True, "griffin_root": str(root)}), encoding="utf-8")

            old = os.environ.get("GFL_DISABLED_PLUGINS")
            os.environ["GFL_DISABLED_PLUGINS"] = "gfl-griffin-economy,gfl-griffin-integrity"
            try:
                self.assertFalse(is_plugin_enabled("gfl-griffin-economy"))
                mgr = GriffinHomeManager(griffin_root=root, state_path=state_path)
                mgr.init_public_area()
                # Shop catalog should NOT be auto-created when economy is disabled
                self.assertFalse(mgr.shop_path.exists())

                gm = GchatRoomManager(griffin_root=root, state_path=state_path)
                st_res = gm.start_room("咖啡厅", ["M4A1", "AR15"], topic="测试", conversation_id="cid-1")
                self.assertTrue(st_res["ok"])
                ap_res = gm.append_turn(
                    st_res["room_id"],
                    "M4A1",
                    "*她递过一杯咖啡。*",
                    transfer={"to": "AR15", "amount": 20, "memo": "AA"},
                )
                self.assertFalse(ap_res["ok"])
                self.assertEqual(ap_res["error"], "ECONOMY_MODULE_DISABLED")
            finally:
                if old is None:
                    os.environ.pop("GFL_DISABLED_PLUGINS", None)
                else:
                    os.environ["GFL_DISABLED_PLUGINS"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
