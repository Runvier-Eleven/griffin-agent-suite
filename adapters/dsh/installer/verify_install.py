#!/usr/bin/env python3
"""gfl-voice + 格里芬家园 dsh 安装验证与 MCP stdio JSON-RPC 冒烟测试脚本。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List


def ensure_utf8_stdio() -> None:
    for s in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, s, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def run_verify(install_dir: Path, state_path: Path, python_exe: str) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    # 1. 核心文件完整性
    required_files = [
        ("state.json", state_path),
        ("voice_kb_mcp.py", install_dir / "scripts" / "voice_kb_mcp.py"),
        ("griffin_home.py", install_dir / "scripts" / "griffin_home.py"),
        ("gchat_manager.py", install_dir / "scripts" / "gchat_manager.py"),
        ("kb_toggle.py", install_dir / "scripts" / "kb_toggle.py"),
        ("plugin-gfl-voice/index.mjs", install_dir / "plugin-gfl-voice" / "index.mjs"),
    ]
    for label, fp in required_files:
        record(f"file:{label}", fp.is_file(), str(fp))

    # 2. 解析 state.json 并检查格里芬目录健康度
    state_data: Dict[str, Any] = {}
    if state_path.is_file():
        try:
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            record("state:parse", True, f"active_character={state_data.get('active_character')}")
        except Exception as exc:
            record("state:parse", False, f"JSON 解析失败: {exc}")

    griffin_root = Path(str(state_data.get("griffin_root") or (Path.home() / "griffin"))).expanduser()
    record("griffin:root_exists", griffin_root.is_dir(), str(griffin_root))
    record(
        "griffin:global_rules",
        (griffin_root / "格里芬公共区" / "全局规则.md").is_file(),
        str(griffin_root / "格里芬公共区" / "全局规则.md"),
    )
    record(
        "griffin:registry",
        (griffin_root / "_meta" / "registry.json").is_file(),
        str(griffin_root / "_meta" / "registry.json"),
    )

    # 3. MCP stdio JSON-RPC 冒烟测试
    mcp_script = install_dir / "scripts" / "voice_kb_mcp.py"
    if mcp_script.is_file():
        env = dict(os.environ)
        env["GFL_VOICE_STATE"] = str(state_path)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        has_db = bool(
            (state_data.get("kb_db_gfl1") and Path(str(state_data["kb_db_gfl1"])).is_file())
            or (state_data.get("kb_db_gfl2") and Path(str(state_data["kb_db_gfl2"])).is_file())
        )

        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "gfl_state_get", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "griffin_status", "arguments": {}}},
        ]
        if has_db:
            reqs.append(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "search_gfl_lore", "arguments": {"query": "UMP45", "top_k": 2}},
                }
            )

        proc = subprocess.Popen(
            [python_exe, str(mcp_script)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        try:
            payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reqs)
            out, err = proc.communicate(input=payload, timeout=30)
            lines = [ln for ln in out.splitlines() if ln.strip()]
            resps = [json.loads(ln) for ln in lines]
            by_id = {r.get("id"): r for r in resps}

            r_init = by_id.get(1, {}).get("result", {})
            record("mcp:initialize", bool(r_init.get("serverInfo")), json.dumps(r_init.get("serverInfo", {}), ensure_ascii=False))

            tools = by_id.get(2, {}).get("result", {}).get("tools", [])
            tnames = [t.get("name") for t in tools]
            must_have = ["gfl_state_get", "gfl_state_update", "gfl_session_memory_read", "gfl_session_memory_write", "griffin_status", "set_gpu_kb_mode"]
            missing_tools = [t for t in must_have if t not in tnames]
            record("mcp:tools/list", len(missing_tools) == 0, f"total={len(tnames)}, missing={missing_tools}")

            r_state = json.loads(by_id.get(3, {}).get("result", {}).get("content", [{}])[0].get("text", "{}"))
            record("mcp:gfl_state_get", bool(r_state.get("ok")), f"state_path={r_state.get('state_path')}")

            r_gstat = json.loads(by_id.get(4, {}).get("result", {}).get("content", [{}])[0].get("text", "{}"))
            record("mcp:griffin_status", "max_bytes" in r_gstat, f"level={r_gstat.get('level')}, used_mb={r_gstat.get('used_mb')}")

            if has_db:
                r_lore = json.loads(by_id.get(5, {}).get("result", {}).get("content", [{}])[0].get("text", "{}"))
                record("mcp:search_gfl_lore", "results" in r_lore or "hits" in r_lore or r_lore.get("ok") is True, f"keys={list(r_lore.keys())}")
        except Exception as exc:
            record("mcp:smoke_test", False, f"执行失败: {exc}")
        finally:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
    else:
        record("mcp:smoke_test", False, "voice_kb_mcp.py 不存在")

    all_passed = all(c["status"] == "PASS" for c in checks)
    return {
        "ok": all_passed,
        "summary": "PASS" if all_passed else "FAIL",
        "passed": sum(1 for c in checks if c["status"] == "PASS"),
        "failed": sum(1 for c in checks if c["status"] == "FAIL"),
        "checks": checks,
    }


def main(argv=None) -> int:
    ensure_utf8_stdio()
    p = argparse.ArgumentParser(description="gfl-voice + 格里芬 dsh 安装验证脚本")
    p.add_argument("--install-dir", default=str(Path.home() / ".dsh" / "gfl-voice"), help="安装目录")
    p.add_argument("--state", default=None, help="state.json 路径（默认 <install-dir>/state.json）")
    p.add_argument("--python-exe", default=sys.executable, help="测试 MCP 的 Python 可执行文件")
    p.add_argument("--json", action="store_true", help="输出纯 JSON")
    args = p.parse_args(argv)

    install_dir = Path(args.install_dir).expanduser().resolve()
    state_path = Path(args.state).expanduser().resolve() if args.state else (install_dir / "state.json")
    report = run_verify(install_dir, state_path, args.python_exe)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for c in report["checks"]:
            print(f"[{c['status']}] {c['check']} -> {c['detail']}")
        print(f"\nRESULT: {report['summary']} ({report['passed']} passed, {report['failed']} failed)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
