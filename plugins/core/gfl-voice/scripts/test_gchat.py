#!/usr/bin/env python3
"""Gchat 多人群聊引擎与 MCP 工具自动化测试套件（临时目录运行，零污染真实目录）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from gchat_manager import GchatRoomManager  # noqa: E402


def run_tests() -> None:
    passed = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAILED: {msg}")
        passed += 1

    with tempfile.TemporaryDirectory(prefix="gchat_test_") as tmp:
        tmp_path = Path(tmp)
        root = tmp_path / "格里芬"
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps(
                {
                    "active_character": "M4A1",
                    "chat_mode": True,
                    "session_chat_modes": {},
                    "gchat_subagent_model": "Gemini Neon (Low)",
                    "active_gchats": {},
                    "gpu_kb_mode": False,
                    "griffin_root": str(root),
                    "griffin_max_gb": 5,
                    "card_index": {
                        "M4A1": "~/griffin_workspace/rp/assets/characters/AR小队/M4A1.json",
                        "UMP45": "~/griffin_workspace/rp/assets/characters/404小队/UMP45.json",
                        "HK416": "~/griffin_workspace/rp/assets/characters/404小队/HK416.json",
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        gm = GchatRoomManager(griffin_root=root, state_path=state_path)
        gm.mgr.init_base()

        # 1. 在 M4的家 开房 -> M4的家/lounge/GchatYYYYMMDD-01.md + 客人写 visitor_log.jsonl
        r1 = gm.start_room("M4的家", ["M4", "45", "416"], topic="战后茶话会", conversation_id="conv_1")
        check(r1["ok"] is True, "start_room in M4的家 ok")
        check(r1["location_type"] == "doll_home" and r1["host"] == "M4A1", "resolved doll_home host=M4A1")
        check(r1["room_id"].endswith("-01"), f"first room ends with -01 ({r1['room_id']})")
        check(Path(r1["file_path"]).parent == root / "M4的家/lounge", "room file inside M4的家/lounge/")
        check(len(r1["actor_profiles"]) == 3, "3 actor profiles returned")
        vlogs = (root / "M4的家/lounge/visitor_log.jsonl").read_text(encoding="utf-8")
        check("UMP45" in vlogs and "HK416" in vlogs and "gchat_join" in vlogs, "guests logged in M4的家 visitor_log.jsonl")

        # 2. 同日同地再开房 -> -02，公共地点咖啡厅 -> 格里芬公共区/咖啡厅/GchatYYYYMMDD-03.md
        r2 = gm.start_room("M4的家", ["M4A1", "UMP9"], topic="二次复盘")
        check(r2["ok"] is True and r2["room_id"].endswith("-02"), f"second room incremented to -02 ({r2['room_id']})")

        r3 = gm.start_room("咖啡厅", ["UMP9", "G11"], topic="下午茶")
        check(r3["ok"] is True and r3["location_type"] == "public", "public location resolved")
        check(Path(r3["file_path"]).parent == root / "格里芬公共区/咖啡厅", "public room inside 格里芬公共区/咖啡厅/")

        # 3. 原子追加指挥官与人形发言 + .objct 赠礼
        a1 = gm.append_turn(r1["room_id"], "指挥官", "大家刚忙完任务，先在 M4 客厅歇会儿吧。")
        check(a1["ok"] is True and a1["turn_count"] == 1, "commander turn appended")

        a2 = gm.append_turn(r1["room_id"], "M4A1", "嗯，茶刚泡好，请用。")
        check(a2["ok"] is True and a2["turn_count"] == 2, "M4A1 turn appended")

        a3 = gm.append_turn(
            r1["room_id"],
            "UMP45",
            "哎呀，那我就不客气了。顺手带了点小点心放礼物篮里啦。",
            gift={"to": "M4A1", "item_name": "黄油曲奇.objct", "description": "45 顺路买的罐装曲奇"},
        )
        check(a3["ok"] is True and a3["gift"] is not None, "UMP45 turn with gift appended")
        check((root / "M4的家/lounge/礼物篮/黄油曲奇.objct").is_file(), "gift .objct saved in M4的家/lounge/礼物篮/")

        # 4. 读取房间与动态加人/离场
        rd = gm.read_room(r1["room_id"], tail_lines=50)
        check(rd["ok"] is True and "黄油曲奇.objct" in rd["content"], "read_room contains appended transcript & gift")

        add_r = gm.add_participant(r1["room_id"], "UMP9")
        check(add_r["ok"] is True and "UMP9" in add_r["participants"], "dynamic add_participant ok")
        rem_r = gm.remove_participant(r1["room_id"], "UMP9")
        check(rem_r["ok"] is True and "UMP9" not in rem_r["participants"], "dynamic remove_participant ok")

        # 5. 5 GB 容量闸门模拟测试
        cur_bytes, _ = gm.mgr.compute_usage_bytes()
        gm_full = GchatRoomManager(griffin_root=root, state_path=state_path, max_bytes=cur_bytes + 5)
        blocked = gm_full.append_turn(r1["room_id"], "HK416", "这条消息超过配额应该被拦截" * 10)
        check(blocked["ok"] is False and blocked["error"] == "QUOTA_EXCEEDED", "Gchat append blocked when quota exceeded")

        # 6. 散场自动沉淀：全员 memory/sessions/Gchat[日期编号].md + 两两 relations.json 更新
        cl = gm.close_room(r1["room_id"], summary_md="M4、45、416 在 M4 客厅喝茶聊战后整备，45 送了一罐黄油曲奇。")
        check(cl["ok"] is True, "close_room ok")
        check(len(cl["archived_memories"]) == 3, "3 participant session memories written")
        check(len(cl["updated_relation_pairs"]) == 3, "3 pairwise relations updated (M4-45, M4-416, 45-416)")
        for home_dir in ("M4的家", "UMP45的家", "HK416的家"):
            mp = root / home_dir / "memory/sessions" / f"{r1['room_id']}.md"
            check(mp.is_file() and r1["room_id"] in mp.read_text(encoding="utf-8"), f"{home_dir} archived session memory")

        m4_rels = json.loads((root / "M4的家/relations/relations.json").read_text(encoding="utf-8"))
        check("UMP45" in m4_rels and r1["room_id"] in m4_rels["UMP45"].get("last_event", ""), "M4 <-> UMP45 relation updated")

        # 关闭后不可继续发言
        after_close = gm.append_turn(r1["room_id"], "M4A1", "散场后再说话应报错")
        check(after_close["ok"] is False and after_close["error"] == "ROOM_CLOSED", "closed room rejects new turns")

        # 7. MCP stdio JSON-RPC 全链路冒烟
        env = dict(os.environ)
        env["GFL_VOICE_STATE"] = str(state_path)
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT_DIR / "voice_kb_mcp.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "griffin_gchat_start",
                        "arguments": {"location": "训练场", "participants": ["AR15", "RO635"], "topic": "实弹演练复盘"},
                    },
                },
            ]
            assert proc.stdin and proc.stdout
            for r in reqs:
                proc.stdin.write(json.dumps(r) + "\n")
            proc.stdin.flush()
            proc.stdin.close()
            resps = [json.loads(ln) for ln in proc.stdout.read().splitlines() if ln.strip()]
            check(len(resps) == 3, f"MCP returned 3 responses (got {len(resps)})")
            tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
            for expected in ("griffin_gchat_start", "griffin_gchat_append", "griffin_gchat_read", "griffin_gchat_close"):
                check(expected in tool_names, f"MCP exposes {expected}")
            started = json.loads(resps[2]["result"]["content"][0]["text"])
            check(started["ok"] is True and "训练场" in started["file_path"], "MCP griffin_gchat_start created room in 训练场")
        finally:
            proc.kill()
            proc.wait()

    print(f"ALL {passed} GCHAT & MCP ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_tests()
