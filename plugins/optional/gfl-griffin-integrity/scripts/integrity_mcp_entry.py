#!/usr/bin/env python3
"""MCP server entry for gfl-griffin-integrity (pure stdlib Python)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict

def _resolve_core_dir() -> Path:
    env_dir = os.environ.get("GFL_CORE_DIR")
    if env_dir:
        return Path(env_dir)
    resolved = Path(__file__).resolve()
    for idx in (3, 4):
        if len(resolved.parents) > idx:
            cand = resolved.parents[idx] / "gfl_core"
            if cand.is_dir():
                return cand
    return Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")) / "gfl_core"


CORE_DIR = _resolve_core_dir()
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from griffin_registry import DEFAULT_GRIFFIN_ROOT, RegistryManager  # noqa: E402
from griffin_watchdog import (  # noqa: E402
    ensure_watchdog_running,
    list_quarantine,
    scan_once,
    stop_watchdog,
    watchdog_status,
)
from mcp_stdio import serve_mcp  # noqa: E402
from state_store import load_state  # noqa: E402

STATE_PATH = Path(
    os.environ.get("GFL_VOICE_STATE")
    or (
        Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
        / "plugins"
        / "gfl-voice"
        / "state.json"
    )
)

SERVER_INFO = {"name": "gfl-griffin-integrity", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_verify_integrity",
        "description": "对 格里芬家园目录 执行只读完整性核验：校验 registry.jsonl 哈希链、所有目录 .deed 地契、.objct 唯一性与签名、以及受保护记忆/文档哈希。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_and_clean": {
                    "type": "boolean",
                    "description": "若为 true，同时触发一次违建隔离/清理巡检（scan-once）；默认 false 仅只读核验",
                }
            },
        },
    },
    {
        "name": "griffin_watchdog_status",
        "description": "查看本机按需违建监控进程（griffin_watchdog.py）运行状态，或按需启动（start）/停止（stop）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "start", "stop", "scan_once"],
                    "description": "默认 status",
                }
            },
        },
    },
    {
        "name": "griffin_quarantine_list",
        "description": "列出 _meta/quarantine/ 7天隔离缓冲区的批次清单与近期 _meta/watchdog_audit.jsonl 违建审计记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "返回最近条数，默认 30"}
            },
        },
    },
    {
        "name": "griffin_issue_deed",
        "description": "为格里芬内指定合法目录签发或补签 Ed25519 空间地契（.deed）并写入 active_index.json。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rel_path": {"type": "string", "description": "相对格里芬根目录的路径，如 M4的家/locker/新箱子"},
                "owner": {"type": "string", "description": "可选：空间归属者"},
                "tier": {"type": "string", "enum": ["L1", "L2", "L3"], "description": "可选：门禁等级"},
            },
            "required": ["rel_path"],
        },
    },
]


def _griffin_root() -> Path:
    st = load_state(STATE_PATH)
    return Path(st.get("griffin_root", str(DEFAULT_GRIFFIN_ROOT))).resolve()


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    root = _griffin_root()
    if name == "griffin_verify_integrity":
        if bool(args.get("scan_and_clean", False)):
            return scan_once(griffin_root=root, state_path=STATE_PATH)
        return RegistryManager(griffin_root=root).verify_integrity()
    if name == "griffin_watchdog_status":
        action = str(args.get("action", "status")).strip().lower()
        if action == "start":
            res = ensure_watchdog_running(griffin_root=root, state_path=STATE_PATH)
            res["status"] = watchdog_status(griffin_root=root, state_path=STATE_PATH)
            return res
        if action == "stop":
            return stop_watchdog(griffin_root=root)
        if action == "scan_once":
            return scan_once(griffin_root=root, state_path=STATE_PATH)
        return watchdog_status(griffin_root=root, state_path=STATE_PATH)
    if name == "griffin_quarantine_list":
        return list_quarantine(griffin_root=root, limit=int(args.get("limit", 30)))
    if name == "griffin_issue_deed":
        rel = str(args.get("rel_path", "")).strip().lstrip("/")
        if not rel or ".." in rel.split("/") or rel == "_meta" or rel.startswith("_meta/"):
            return {"ok": False, "error": "INVALID_REL_PATH", "message": f"非法目录路径: {rel!r}"}
        target = (root / rel).resolve()
        if root not in target.parents:
            return {"ok": False, "error": "PATH_OUTSIDE_ROOT", "message": "目标路径超出格里芬根目录"}
        deed = RegistryManager(griffin_root=root).seal_dir(
            target,
            owner=args.get("owner"),
            tier=args.get("tier"),
            origin="MCP",
        )
        return {"ok": True, "deed": deed}
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
