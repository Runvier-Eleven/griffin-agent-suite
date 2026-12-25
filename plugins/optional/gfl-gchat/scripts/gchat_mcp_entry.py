#!/usr/bin/env python3
"""MCP server entry for gfl-gchat (pure stdlib Python)."""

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

from gchat_manager import GchatRoomManager  # noqa: E402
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

SERVER_INFO = {"name": "gfl-gchat", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_gchat_start",
        "description": (
            "开启 Gchat 多人群聊房间：在指定地点（某人形家 lounge/ 或 格里芬公共区/<地点>/）生成 GchatYYYYMMDD-NN.md，"
            "自动记录访客日志并返回各参与人形的资产路径，供场控派发 N 个 gfl-gchat-actor 子代理。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "location": {"type": "string", "description": "聚会地点（如 M4的家、UMP45的家、咖啡厅、训练场）"},
                "participants": {"type": "array", "items": {"type": "string"}, "description": "参与人形列表"},
                "topic": {"type": "string", "description": "聚会主题（可选）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["location", "participants"],
        },
    },
    {
        "name": "griffin_gchat_append",
        "description": "向活跃的 Gchat 房间文件原子追加一条指挥官或人形的发言（可选附带 .objct 赠礼或 .mny 采购币转账，自动走 5 GB 容量闸门）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string", "description": "如 Gchat20261224-01"},
                "speaker": {"type": "string", "description": "发言者名（指挥官 或 人形名）"},
                "content": {"type": "string", "description": "发言正文"},
                "gift": {"type": "object", "description": "可选赠礼 {to, item_name, description, tags}"},
                "transfer": {"type": "object", "description": "可选现场转账 {to, amount, memo}（需启用 gfl-griffin-economy）"},
            },
            "required": ["room_id", "speaker", "content"],
        },
    },
    {
        "name": "griffin_gchat_read",
        "description": "读取指定 Gchat 房间的元信息与最新对话窗口内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string"},
                "tail_lines": {"type": "integer"},
            },
            "required": ["room_id"],
        },
    },
    {
        "name": "griffin_gchat_close",
        "description": "结束 Gchat 房间：写入散场记录，自动为所有参与人形归档 memory/sessions/Gchat[日期编号].md，并更新两两 relations.json。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_id": {"type": "string"},
                "summary_md": {"type": "string", "description": "场控总结的聚会纪要（可选）"},
            },
            "required": ["room_id"],
        },
    },
]


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    gm = GchatRoomManager(state_path=STATE_PATH)
    if name == "griffin_gchat_start":
        return gm.start_room(
            location=str(args.get("location", "")),
            participants=list(args.get("participants", [])),
            topic=str(args.get("topic", "")),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_gchat_append":
        return gm.append_turn(
            room_id=str(args.get("room_id", "")),
            speaker=str(args.get("speaker", "")),
            content=str(args.get("content", "")),
            gift=args.get("gift"),
            transfer=args.get("transfer"),
        )
    if name == "griffin_gchat_read":
        return gm.read_room(
            room_id=str(args.get("room_id", "")),
            tail_lines=int(args.get("tail_lines", 80)),
        )
    if name == "griffin_gchat_close":
        return gm.close_room(
            room_id=str(args.get("room_id", "")),
            summary_md=str(args.get("summary_md", "")),
        )
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
