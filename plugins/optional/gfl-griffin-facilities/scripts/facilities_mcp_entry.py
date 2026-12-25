#!/usr/bin/env python3
"""MCP server entry for gfl-griffin-facilities (pure stdlib Python)."""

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

from griffin_facilities import FacilityManager  # noqa: E402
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

SERVER_INFO = {"name": "gfl-griffin-facilities", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_facility_list",
        "description": "列出格里芬内所有已建成的 .bud 设施蓝图及其运行态摘要（双向商店回收汇率表、工厂产能统计、个性化设施运营记录）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tier": {"type": "string", "enum": ["infrastructure", "personalized"], "description": "按设施层级过滤（可选）"},
                "facility_type": {"type": "string", "description": "按设施类型过滤，如 bidirectional_shop / factory / liquor_shop（可选）"},
            },
        },
    },
    {
        "name": "griffin_facility_build",
        "description": "建造并签发新的 .bud 唯一签名设施蓝图（仅指挥官或格里芬后勤可签发；基础设施强制 allow_doll_will=false，个性化设施绑定 operator 人形）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string", "description": "签发人（必须为 指挥官 或 格里芬后勤）"},
                "name": {"type": "string", "description": "设施名称"},
                "tier": {"type": "string", "enum": ["infrastructure", "personalized"]},
                "facility_type": {"type": "string", "description": "设施类型（bidirectional_shop / factory / liquor_shop / custom 等）"},
                "owner": {"type": "string", "description": "归属方（如 格里芬后勤 或 指定人形）"},
                "operator": {"type": "string", "description": "个性化设施运营人形（仅 personalized 需要）"},
                "description": {"type": "string", "description": "设施简介"},
                "config": {"type": "object", "description": "设施蓝图配置（配方、商品目录、初始回收汇率等）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "name", "tier", "facility_type", "owner"],
        },
    },
    {
        "name": "griffin_facility_use",
        "description": "使用基础设施（tier=infrastructure，客观规则执行）：支持 shop_buy、shop_sell、produce（工厂配方生产）及指挥官调整汇率 set_rate；严禁人形意志越权。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string", "description": "使用者（人形名或指挥官）"},
                "building_id": {"type": "string", "description": "设施 building_id 或名称"},
                "action": {"type": "string", "enum": ["shop_buy", "shop_sell", "produce", "set_rate"]},
                "params": {"type": "object", "description": "动作参数（如 item_id/quantity、item_path、recipe_id/input_paths、default_rate/item_id/category/rate）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "building_id", "action"],
        },
    },
    {
        "name": "griffin_facility_sell",
        "description": "在双向后勤商店出售合法 .objct 物品换取 .mny 采购币（按运行态回收汇率表计算折价，默认 0.65；国库现金不足时严守不增发原则返回 TREASURY_INSUFFICIENT 且保留物品完好）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "seller": {"type": "string", "description": "出售人（人形名或指挥官）"},
                "item_path": {"type": "string", "description": "要出售的 .objct 绝对路径"},
                "building_id": {"type": "string", "description": "双向商店 building_id 或名称（默认 格里芬后勤双向交易所）"},
                "memo": {"type": "string", "description": "交易备注（可选）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["seller", "item_path"],
        },
    },
    {
        "name": "griffin_facility_operate",
        "description": "原子提交个性化设施（tier=personalized）中由 gfl-facility-operator 人形子代理做出的经营决策（接待/拒绝、定价或熟人折扣、定制 .objct 交付与 .mny 结算）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "visitor": {"type": "string", "description": "来访顾客（人形名或指挥官）"},
                "building_id": {"type": "string", "description": "个性化设施 building_id 或名称"},
                "operator_decision": {
                    "type": "object",
                    "description": "运营人形子代理返回的决策 JSON：{accepted, item_id, custom_item, price_mny, operator_note, narrative, reason}",
                },
                "conversation_id": {"type": "string"},
            },
            "required": ["visitor", "building_id", "operator_decision"],
        },
    },
]


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    fm = FacilityManager(state_path=STATE_PATH)
    if name == "griffin_facility_list":
        return fm.list_facilities(
            tier=args.get("tier"),
            facility_type=args.get("facility_type"),
        )
    if name == "griffin_facility_build":
        return fm.build_facility(
            actor=str(args.get("actor", "")),
            name=str(args.get("name", "")),
            tier=str(args.get("tier", "")),
            facility_type=str(args.get("facility_type", "")),
            owner=str(args.get("owner", "")),
            operator=args.get("operator"),
            config=args.get("config"),
            description=str(args.get("description", "")),
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_facility_use":
        return fm.use_infrastructure(
            actor=str(args.get("actor", "")),
            building_ref=str(args.get("building_id", "")),
            action=str(args.get("action", "")),
            params=args.get("params") or {},
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_facility_sell":
        return fm.use_infrastructure(
            actor=str(args.get("seller", "")),
            building_ref=str(args.get("building_id") or "格里芬后勤双向交易所"),
            action="shop_sell",
            params={
                "item_path": str(args.get("item_path", "")),
                "memo": str(args.get("memo", "")),
            },
            conversation_id=args.get("conversation_id"),
        )
    if name == "griffin_facility_operate":
        return fm.commit_personalized_service(
            actor=str(args.get("visitor", "")),
            building_ref=str(args.get("building_id", "")),
            operator_decision=args.get("operator_decision") or {},
            conversation_id=args.get("conversation_id"),
        )
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
