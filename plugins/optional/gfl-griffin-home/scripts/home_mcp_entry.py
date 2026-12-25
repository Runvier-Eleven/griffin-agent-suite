#!/usr/bin/env python3
"""MCP server entry for gfl-griffin-home (pure stdlib Python, zero GPU)."""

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

from griffin_home import GriffinHomeManager  # noqa: E402
from griffin_watchdog import ensure_watchdog_running  # noqa: E402
from mcp_stdio import serve_mcp  # noqa: E402

STATE_PATH = Path(
    os.environ.get("GFL_VOICE_STATE")
    or (
        Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
        / "plugins"
        / "gfl-voice"
        / "state.json"
    )
)

SERVER_INFO = {"name": "gfl-griffin-home", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_status",
        "description": "查看 格里芬家园目录 的实时空间占用、5 GB 配额占比、各家目录大小及 80%/95%/100% 预警级别。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "auto_compress": {"type": "boolean", "description": "达到 95% 时是否自动压缩旧日志，默认 false"}
            },
        },
    },
    {
        "name": "griffin_write_session_summary",
        "description": (
            "【非 Chat 模式与 Chat 模式通用】将会话纪要单向写入指定人形家目录的 memory/sessions/<conversation_id>.md。"
            "在非 Chat 模式会话中，这是唯一允许访问家目录的入口，不会回传家目录任何现有数据。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "character": {"type": "string", "description": "角色名或别名（如 M4 / M4A1 / UMP45）"},
                "conversation_id": {"type": "string", "description": "当前会话 ID"},
                "summary_md": {"type": "string", "description": "Markdown 格式的会话纪要正文"},
                "title": {"type": "string", "description": "可选小标题"},
            },
            "required": ["character", "conversation_id", "summary_md"],
        },
    },
    {
        "name": "griffin_read_home",
        "description": "【仅 Chat 模式】以 actor 身份读取 target 人形的家目录区域（overview/house_rules/lounge/locker/memory/relations/private），自动执行门禁与留痕。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string"},
                "target": {"type": "string"},
                "area": {"type": "string", "enum": ["overview", "house_rules", "lounge", "locker", "memory", "relations", "private"]},
                "conversation_id": {"type": "string"},
                "stealth_probe": {"type": "boolean"},
                "limit": {"type": "integer"},
            },
            "required": ["actor", "target", "conversation_id"],
        },
    },
    {
        "name": "griffin_write_home",
        "description": "【仅 Chat 模式】向本人家目录写入日记（diary）、心智备忘（mind_notes）、长期记忆（memory）、关系（relation）或补充家规（house_rules）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string"},
                "area": {"type": "string", "enum": ["diary", "mind_notes", "memory", "relation", "house_rules"]},
                "content": {},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "area", "content", "conversation_id"],
        },
    },
    {
        "name": "griffin_item",
        "description": "【仅 Chat 模式】管理人形家目录中的容器文件夹（locker/lounge 下）与 .objct 物品文件（list/mkdir/put/inspect/move/take）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string"},
                "target": {"type": "string"},
                "op": {"type": "string", "enum": ["list", "mkdir", "put", "inspect", "move", "take"]},
                "zone": {"type": "string", "enum": ["locker", "lounge"]},
                "container": {"type": "string"},
                "item_name": {"type": "string", "description": "物品名（自动规范为 .objct 扩展名）"},
                "item_data": {"type": "object"},
                "dest_zone": {"type": "string", "enum": ["locker", "lounge"]},
                "dest_container": {"type": "string"},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "target", "op", "conversation_id"],
        },
    },
    {
        "name": "griffin_visit",
        "description": "【仅 Chat 模式】人形串门：强制在对方 visitor_log.jsonl 留痕，可在留言板/信箱留话，并可选向对方 lounge/礼物篮 放入 .objct 赠礼。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "visitor": {"type": "string"},
                "host": {"type": "string"},
                "message": {"type": "string"},
                "channel": {"type": "string", "enum": ["guestbook", "mailbox"]},
                "gift_name": {"type": "string"},
                "gift_data": {"type": "object"},
                "conversation_id": {"type": "string"},
            },
            "required": ["visitor", "host", "conversation_id"],
        },
    },
    {
        "name": "griffin_public_board",
        "description": "【仅 Chat 模式】读取或发布格里芬公共区（全局规则、公告栏、咖啡厅、容量预警）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string"},
                "action": {"type": "string", "enum": ["read", "post"]},
                "board": {"type": "string", "enum": ["bulletin", "cafe"]},
                "message": {"type": "string"},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "conversation_id"],
        },
    },
    {
        "name": "griffin_free_roam",
        "description": "【仅 Chat 模式】手动触发一轮格里芬人形轻量随机串门，按各自家规与门禁落盘留言、.objct 赠礼与咖啡厅动态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "seed": {"type": "integer"},
                "conversation_id": {"type": "string"},
            },
            "required": ["conversation_id"],
        },
    },
]


def _get_mgr() -> GriffinHomeManager:
    return GriffinHomeManager(state_path=STATE_PATH)


def _ping_watchdog(mgr: GriffinHomeManager) -> None:
    try:
        ensure_watchdog_running(griffin_root=mgr.root, state_path=STATE_PATH)
    except Exception:
        pass


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    mgr = _get_mgr()
    _ping_watchdog(mgr)
    if name == "griffin_status":
        return mgr.storage_status(auto_compress=bool(args.get("auto_compress", False)))
    if name == "griffin_write_session_summary":
        return mgr.write_session_summary(
            character=str(args.get("character", "")),
            conversation_id=str(args.get("conversation_id", "")),
            summary_md=str(args.get("summary_md", "")),
            title=str(args.get("title", "会话纪要")),
        )
    if name == "griffin_read_home":
        return mgr.read_home(
            actor=str(args.get("actor", "")),
            target=str(args.get("target", "")),
            area=str(args.get("area", "overview")),
            conversation_id=args.get("conversation_id"),
            stealth_probe=bool(args.get("stealth_probe", False)),
            limit=int(args.get("limit", 20)),
        )
    if name == "griffin_write_home":
        return mgr.write_home(
            actor=str(args.get("actor", "")),
            area=str(args.get("area", "")),
            content=args.get("content", ""),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_item":
        return mgr.item_op(
            actor=str(args.get("actor", "")),
            target=str(args.get("target", "")),
            op=str(args.get("op", "list")),
            zone=str(args.get("zone", "locker")),
            container=str(args.get("container", "")),
            item_name=str(args.get("item_name", "")),
            item_data=args.get("item_data"),
            dest_zone=args.get("dest_zone"),
            dest_container=args.get("dest_container"),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_visit":
        return mgr.visit(
            visitor=str(args.get("visitor", "")),
            host=str(args.get("host", "")),
            message=str(args.get("message", "")),
            channel=str(args.get("channel", "guestbook")),
            gift_name=str(args.get("gift_name", "")),
            gift_data=args.get("gift_data"),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_public_board":
        return mgr.public_board(
            actor=str(args.get("actor", "")),
            action=str(args.get("action", "read")),
            board=str(args.get("board", "bulletin")),
            message=str(args.get("message", "")),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_free_roam":
        return mgr.free_roam(
            count=int(args.get("count", 3)),
            seed=args.get("seed"),
            conversation_id=args.get("conversation_id"),
        )
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
