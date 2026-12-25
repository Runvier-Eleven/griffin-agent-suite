#!/usr/bin/env python3
"""格里芬家园引擎与 MCP 集成自动化测试套件（在临时目录运行，零污染真实目录）。"""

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

from griffin_home import GriffinHomeManager, ITEM_EXT  # noqa: E402


def _write_state(path: Path, chat_default: bool = False, sessions=None, griffin_root: Path = None) -> None:
    st = {
        "active_character": "M4A1",
        "chat_mode": chat_default,
        "session_chat_modes": sessions or {},
        "gpu_kb_mode": False,
        "griffin_root": str(griffin_root) if griffin_root else "~/griffin_workspace/griffin",
        "griffin_max_gb": 5,
    }
    path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def run_tests() -> None:
    passed = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAILED: {msg}")
        passed += 1

    with tempfile.TemporaryDirectory(prefix="griffin_test_") as tmp:
        tmp_path = Path(tmp)
        root = tmp_path / "格里芬"
        # 模拟用户预先存在的 M4的家
        (root / "M4的家").mkdir(parents=True)
        (root / "M4的家" / "existing_marker.txt").write_text("keep-me", encoding="utf-8")
        state_path = tmp_path / "state.json"
        _write_state(
            state_path,
            chat_default=False,
            sessions={"sess_chat": True, "sess_work": False},
            griffin_root=root,
        )

        mgr = GriffinHomeManager(griffin_root=root, state_path=state_path)

        # 1. 初始化与复用 M4的家 + 9 家 + 按需第 10 家
        res = mgr.init_base()
        check(res["ok"] is True, "init_base ok")
        check(len(res["initialized_homes"]) == 9, "9 core homes initialized")
        check((root / "M4的家" / "existing_marker.txt").is_file(), "M4的家 existing file preserved")
        check((root / "M4的家" / "house_rules.md").is_file(), "M4的家 house_rules.md created")
        check((root / "SOP2的家" / "locker" / "铁血零件盒" / "铁血眼球模块.objct").is_file(), "SOP2 starter .objct created")
        check((root / "格里芬公共区" / "全局规则.md").is_file(), "public global rules created")

        kalina = mgr.ensure_home("格琳娜")
        check(kalina["home_dir"] == "格琳娜的家", "on-demand 10th home created")
        check((root / "格琳娜的家" / "lounge" / "礼物篮").is_dir(), "on-demand home container created")

        # 2. 分会话模式隔离：非 Chat 模式只允许单向写纪要，禁止读取/物品/串门
        check(mgr.is_chat_mode("sess_work") is False, "sess_work is non-chat")
        check(mgr.is_chat_mode("sess_chat") is True, "sess_chat is chat")
        check(mgr.is_chat_mode("sess_unknown") is False, "fallback to default chat_mode=False")

        sum_res = mgr.write_session_summary("M4", "sess_work", "完成了格里芬家园方案审阅。", title="工作纪要")
        check(sum_res["ok"] is True and sum_res["mode"] == "non_chat_write_only", "non-chat session summary write allowed")
        check("M4的家" in sum_res["written_path"], "alias M4 resolved to M4的家")

        for label, r in [
            ("read_home", mgr.read_home("M4A1", "M4A1", "overview", conversation_id="sess_work")),
            ("item_list", mgr.item_op("M4A1", "M4A1", "list", conversation_id="sess_work")),
            ("visit", mgr.visit("UMP9", "UMP45", message="hi", conversation_id="sess_work")),
            ("free_roam", mgr.free_roam(count=1, conversation_id="sess_work")),
        ]:
            check(r["ok"] is False and r["error"] == "NON_CHAT_MODE_READ_FORBIDDEN", f"non-chat blocks {label}")

        # 3. Chat 模式容器文件夹与 .objct 物品全生命周期
        ov = mgr.read_home("M4A1", "M4A1", "overview", conversation_id="sess_chat")
        check(ov["ok"] is True and "house_rules" in ov, "chat mode owner overview allowed")

        mk = mgr.item_op("M4A1", "M4A1", "mkdir", zone="locker", container="应急包/医疗盒", conversation_id="sess_chat")
        check(mk["ok"] is True and (root / "M4的家/locker/应急包/医疗盒").is_dir(), "nested container folder created")

        bad_ext = mgr.item_op("M4A1", "M4A1", "put", zone="locker", container="应急包", item_name="hack.txt", conversation_id="sess_chat")
        check(bad_ext["ok"] is False and bad_ext["error"] == "INVALID_ITEM_NAME", "non-.objct extension rejected")

        bad_trav = mgr.item_op("M4A1", "M4A1", "put", zone="locker", container="../private", item_name="a.objct", conversation_id="sess_chat")
        check(bad_trav["ok"] is False and bad_trav["error"] == "INVALID_PATH", "path traversal rejected")

        put = mgr.item_op(
            "M4A1",
            "M4A1",
            "put",
            zone="locker",
            container="应急包/医疗盒",
            item_name="急救绷带",
            item_data={"description": "无菌压缩绷带", "quantity": 2},
            conversation_id="sess_chat",
        )
        check(put["ok"] is True and put["item_path"].endswith(f"急救绷带{ITEM_EXT}"), "auto-appended .objct extension")

        mv = mgr.item_op(
            "M4A1",
            "M4A1",
            "move",
            zone="locker",
            container="应急包/医疗盒",
            item_name="急救绷带.objct",
            dest_zone="locker",
            dest_container="礼物盒",
            conversation_id="sess_chat",
        )
        check(mv["ok"] is True and (root / "M4的家/locker/礼物盒/急救绷带.objct").is_file(), "item moved between containers")

        tk = mgr.item_op("M4A1", "M4A1", "take", zone="locker", container="礼物盒", item_name="急救绷带.objct", conversation_id="sess_chat")
        check(tk["ok"] is True and not (root / "M4的家/locker/礼物盒/急救绷带.objct").exists(), "item taken & removed")

        # 4. 门禁分级 + 角色特规 + 留痕
        # L1 客厅开放 + 留痕
        l1 = mgr.read_home("UMP9", "M4A1", "lounge", conversation_id="sess_chat")
        check(l1["ok"] is True, "L1 lounge readable by visitor")
        vlogs = (root / "M4的家/lounge/visitor_log.jsonl").read_text(encoding="utf-8")
        check("UMP9" in vlogs, "visitor logged in visitor_log.jsonl")

        # HK416 L2 高门槛拒绝 + 扣信任
        deny_416 = mgr.read_home("M4 SOPMOD II", "HK416", "locker", conversation_id="sess_chat")
        check(deny_416["ok"] is False and deny_416["error"] == "ACCESS_DENIED", "HK416 denies non-404 locker access")

        # 同小队 L2 允许
        ok_404 = mgr.read_home("UMP9", "HK416", "locker", conversation_id="sess_chat")
        check(ok_404["ok"] is True, "same-squad 404 allowed locker access")

        # UMP45 电子试探特规 -> 阻断且留 [ANOMALOUS_SIGNAL]，RO635 审计检出
        probe = mgr.read_home("UMP45", "RO635", "private", conversation_id="sess_chat", stealth_probe=True)
        check(probe["ok"] is False and probe["error"] == "STEALTH_PROBE_BLOCKED_WITH_TRACE", "UMP45 stealth probe blocked with trace")
        ro_ov = mgr.read_home("RO635", "RO635", "overview", conversation_id="sess_chat")
        check(len(ro_ov["audit_alerts"]) >= 1 and ro_ov["audit_alerts"][-1]["visitor"] == "[ANOMALOUS_SIGNAL]", "RO635 audit detected ANOMALOUS_SIGNAL")

        # G11 睡眠留言挂起 vs 零食唤醒
        v_sleep = mgr.visit("RO635", "G11", message="来核对本周值班表。", conversation_id="sess_chat")
        check(v_sleep["ok"] is True and v_sleep["sleep_queued"] is True, "G11 normal message sleep_queued")
        v_wake = mgr.visit("UMP9", "G11", message="带了零食和饮料给你！", gift_name="柠檬汽水.objct", conversation_id="sess_chat")
        check(v_wake["ok"] is True and v_wake["sleep_queued"] is False, "G11 snack message wakes her up")
        check((root / "G11的家/lounge/礼物篮/柠檬汽水.objct").is_file(), "gift .objct placed in host 礼物篮")

        # Free roam
        fr = mgr.free_roam(count=2, seed=42, conversation_id="sess_chat")
        check(fr["ok"] is True and fr["event_count"] == 2, "free_roam executed 2 visits")

        # 5. 5 GB 闸门模拟测试（80% 双端预警 / 95% 自动压缩 / 100% 硬拦截）
        cur_bytes, _ = mgr.compute_usage_bytes()
        # 构造一个刚好把当前用量置于 ~82% 的小上限管理器
        small_max = int(cur_bytes / 0.82)
        mgr_q = GriffinHomeManager(griffin_root=root, state_path=state_path, max_bytes=small_max)
        q80 = mgr_q.storage_status()
        check(q80["level"] == "warning_80", f"80% warning triggered (got {q80['level']})")
        check(q80["alert_user"] and q80["alert_dolls"], "both user and dolls alerts populated")
        bulletin_txt = (root / "格里芬公共区/公告栏.md").read_text(encoding="utf-8")
        check("一级存储预警" in bulletin_txt, "80% warning posted to 公告栏.md for dolls")

        # 模拟 95% 自动压缩：给 M4的家/lounge/visitor_log.jsonl 写入 >5KB 可压缩日志
        big_log = root / "M4的家/lounge/visitor_log.jsonl"
        with big_log.open("a", encoding="utf-8") as f:
            for i in range(60):
                f.write(json.dumps({"timestamp": "2026-12-24T21:00:00+08:00", "visitor": "UMP9", "action": "visit", "detail": f"padding-{i}-" + "x" * 80}, ensure_ascii=False) + "\n")
        cur_bytes2, _ = mgr.compute_usage_bytes()
        mgr_95 = GriffinHomeManager(griffin_root=root, state_path=state_path, max_bytes=int(cur_bytes2 / 0.96))
        q95 = mgr_95.storage_status(auto_compress=True)
        check(q95["compression"] is not None and q95["compression"]["archived_count"] >= 1, "95% auto-compression archived old logs")

        # 模拟 100% 硬拦截
        cur_bytes3, _ = mgr.compute_usage_bytes()
        mgr_100 = GriffinHomeManager(griffin_root=root, state_path=state_path, max_bytes=cur_bytes3 + 10)
        blocked_write = mgr_100.write_home("M4A1", "diary", "这条日记将超过上限而被硬拦截" * 20, conversation_id="sess_chat")
        check(blocked_write["ok"] is False and blocked_write["error"] == "QUOTA_EXCEEDED", "100% hard quota block works")

        # 6. MCP stdio JSON-RPC 冒烟测试（验证 16 个工具全部注册 + griffin_status 可调）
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
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "griffin_status", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "griffin_read_home",
                        "arguments": {"actor": "M4A1", "target": "M4A1", "area": "overview", "conversation_id": "sess_work"},
                    },
                },
            ]
            assert proc.stdin and proc.stdout
            for r in reqs:
                proc.stdin.write(json.dumps(r) + "\n")
            proc.stdin.flush()
            proc.stdin.close()
            out_lines = [ln for ln in proc.stdout.read().splitlines() if ln.strip()]
            resps = [json.loads(ln) for ln in out_lines]
            check(len(resps) == 4, f"MCP returned 4 responses (got {len(resps)})")
            tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
            for expected in (
                "set_gpu_kb_mode",
                "griffin_status",
                "griffin_write_session_summary",
                "griffin_read_home",
                "griffin_write_home",
                "griffin_item",
                "griffin_visit",
                "griffin_public_board",
                "griffin_free_roam",
            ):
                check(expected in tool_names, f"MCP exposes {expected}")
            st_payload = json.loads(resps[2]["result"]["content"][0]["text"])
            check(st_payload["max_bytes"] == 5 * 1024**3, "MCP griffin_status reports 5 GiB max")
            deny_payload = json.loads(resps[3]["result"]["content"][0]["text"])
            check(deny_payload["error"] == "NON_CHAT_MODE_READ_FORBIDDEN", "MCP enforces non-chat read block")
        finally:
            proc.kill()
            proc.wait()

    print(f"ALL {passed} GRIFFIN HOME & MCP ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_tests()
