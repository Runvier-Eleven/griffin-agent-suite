#!/usr/bin/env python3
"""MCP server entry for gfl-fact (pure stdlib Python)."""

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

from fact_manager import FactSessionManager  # noqa: E402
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

SERVER_INFO = {"name": "gfl-fact", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_fact_start",
        "description": (
            "开启 Fact 自由活动会话：初始化 格里芬公共区/自由活动/FactYYYYMMDD-NN.md 与参与人形初始位置，"
            "动态探测经济模块以确定允许动作白名单，并返回各角色资产路径供场控启动 gfl-fact-actor 子代理。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "participants": {"type": "array", "items": {"type": "string"}, "description": "参与自由活动的人形列表"},
                "rounds": {"type": "integer", "description": "计划轮数（1~8，默认 3）"},
                "topic": {"type": "string", "description": "活动引子或背景（可选）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["participants"],
        },
    },
    {
        "name": "griffin_fact_observe",
        "description": "为指定参与角色生成本轮态势包（个人位置/未读信箱/礼物篮/余额、其他活跃角色位置与同地点偶遇提示、咖啡厅最新动态及允许动作白名单）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "actor": {"type": "string"},
            },
            "required": ["fact_id", "actor"],
        },
    },
    {
        "name": "griffin_fact_commit",
        "description": "原子校验并提交一名角色在本轮选择的 1 个动作（visit/public_post/encounter/item_op/write_private/shop_buy/transfer/rest），落盘并追加到 FactYYYYMMDD-NN.md。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "actor": {"type": "string"},
                "round_idx": {"type": "integer"},
                "narrative": {"type": "string", "description": "2-4 句第三人称斜体叙事"},
                "action": {"type": "object", "description": "结构化动作对象 {type, ...}"},
            },
            "required": ["fact_id", "actor", "round_idx", "narrative", "action"],
        },
    },
    {
        "name": "griffin_fact_read",
        "description": "读取指定 Fact 会话的状态与 FactYYYYMMDD-NN.md 最新实录内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "tail_lines": {"type": "integer"},
            },
            "required": ["fact_id"],
        },
    },
    {
        "name": "griffin_fact_close",
        "description": "结束 Fact 自由活动：封存 FactYYYYMMDD-NN.md 为不可篡改档案，为所有参与角色归档 memory/sessions/Fact*.md 并更新两两 relations.json。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "summary_md": {"type": "string"},
            },
            "required": ["fact_id"],
        },
    },
]


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    fm = FactSessionManager(state_path=STATE_PATH)
    if name == "griffin_fact_start":
        return fm.start_session(
            participants=list(args.get("participants", [])),
            rounds=args.get("rounds"),
            topic=str(args.get("topic", "")),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_fact_observe":
        return fm.build_observation(
            fact_id=str(args.get("fact_id", "")),
            actor=str(args.get("actor", "")),
        )
    if name == "griffin_fact_commit":
        return fm.commit_action(
            fact_id=str(args.get("fact_id", "")),
            actor=str(args.get("actor", "")),
            round_idx=int(args.get("round_idx", 1)),
            narrative=str(args.get("narrative", "")),
            action=args.get("action"),
        )
    if name == "griffin_fact_read":
        return fm.read_session(
            fact_id=str(args.get("fact_id", "")),
            tail_lines=int(args.get("tail_lines", 80)),
        )
    if name == "griffin_fact_close":
        return fm.close_session(
            fact_id=str(args.get("fact_id", "")),
            summary_md=str(args.get("summary_md", "")),
        )
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
