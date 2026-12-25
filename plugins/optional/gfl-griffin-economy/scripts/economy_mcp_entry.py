#!/usr/bin/env python3
"""MCP server entry for gfl-griffin-economy (pure stdlib Python)."""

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

from griffin_economy import GriffinEconomyManager  # noqa: E402
from griffin_home import GriffinHomeManager  # noqa: E402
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

SERVER_INFO = {"name": "gfl-griffin-economy", "version": "1.0.0"}

TOOLS = [
    {
        "name": "griffin_wallet",
        "description": "【仅 Chat 模式】查询指定账户（指挥官 / 格里芬后勤 / 任意人形）的采购币（.mny）余额、活跃 UTXO 钞票、假钞扫描与流水，或合并多张零钱（consolidate）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["balance", "consolidate", "history"], "description": "默认 balance"},
                "owner": {"type": "string", "description": "账户名（如 指挥官 / UMP45 / M4A1 / 格里芬后勤）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["owner", "conversation_id"],
        },
    },
    {
        "name": "griffin_transfer",
        "description": "【仅 Chat 模式】执行采购币（.mny）点对点 UTXO 转账：自动选币找零、Ed25519 双签上链、更新物理 .mny 钞票并投递收款通知。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sender": {"type": "string"},
                "recipient": {"type": "string"},
                "amount": {"type": "integer", "description": "正整数采购币数量"},
                "memo": {"type": "string"},
                "conversation_id": {"type": "string"},
            },
            "required": ["sender", "recipient", "amount", "conversation_id"],
        },
    },
    {
        "name": "griffin_verify_mny",
        "description": "【仅 Chat 模式】仅凭公钥账本与 UTXO 状态验钞（verify_file，区分 VALID/COUNTERFEIT/TAMPERED_SIGNATURE/DOUBLE_SPEND/OWNER_MISMATCH）或审计整条哈希链（verify_chain）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["verify_file", "verify_chain"], "description": "默认 verify_file"},
                "file_path": {"type": "string", "description": "待检验票据的绝对路径（verify_file 时必填）"},
                "expected_owner": {"type": "string", "description": "可选：校验持有人归属"},
                "conversation_id": {"type": "string"},
            },
            "required": ["conversation_id"],
        },
    },
    {
        "name": "griffin_shop",
        "description": "【仅 Chat 模式】查看格里芬公共区后勤商店目录（list）或使用采购币购买商品（buy，资金回流国库并生成真实 .objct 物品，支持 gift_to 赠礼）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "buy"], "description": "默认 list"},
                "buyer": {"type": "string"},
                "item_id": {"type": "string"},
                "quantity": {"type": "integer", "description": "默认 1"},
                "gift_to": {"type": "string", "description": "可选：直接赠予目标人形（放入对方客厅礼物篮）"},
                "conversation_id": {"type": "string"},
            },
            "required": ["conversation_id"],
        },
    },
    {
        "name": "griffin_mint",
        "description": "【仅 Chat 模式】国库拨款或审计增发采购币（仅限 指挥官 或 格里芬后勤 调用，全量上链审计）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string", "description": "操作者（仅限 指挥官 或 格里芬后勤）"},
                "recipient": {"type": "string"},
                "amount": {"type": "integer"},
                "memo": {"type": "string"},
                "conversation_id": {"type": "string"},
            },
            "required": ["actor", "recipient", "amount", "conversation_id"],
        },
    },
]


def _get_econ() -> GriffinEconomyManager:
    return GriffinEconomyManager(home_mgr=GriffinHomeManager(state_path=STATE_PATH))


def call_tool(name: str, args: Dict[str, Any]) -> Any:
    econ = _get_econ()
    cid = args.get("conversation_id")
    if name == "griffin_wallet":
        action = str(args.get("action", "balance"))
        owner = str(args.get("owner", ""))
        if action == "consolidate":
            return econ.consolidate(owner=owner, conversation_id=cid)
        if action == "history":
            return econ.wallet_summary(owner=owner, conversation_id=cid, include_history=True)
        return econ.wallet_summary(owner=owner, conversation_id=cid, include_history=bool(args.get("include_history", True)))
    if name == "griffin_transfer":
        return econ.transfer(
            sender=str(args.get("sender", "")),
            recipient=str(args.get("recipient", "")),
            amount=int(args.get("amount", 0)),
            memo=str(args.get("memo", "")),
            conversation_id=cid,
        )
    if name == "griffin_verify_mny":
        action = str(args.get("action", "verify_file"))
        if action == "verify_chain":
            return econ.verify_chain(conversation_id=cid)
        return econ.verify_mny(
            file_path=str(args.get("file_path", "")),
            expected_owner=args.get("expected_owner"),
            conversation_id=cid,
        )
    if name == "griffin_shop":
        action = str(args.get("action", "list"))
        if action == "buy":
            return econ.shop_buy(
                buyer=str(args.get("buyer", "")),
                item_id=str(args.get("item_id", "")),
                quantity=int(args.get("quantity", 1)),
                gift_to=args.get("gift_to"),
                conversation_id=cid,
            )
        return econ.shop_list(conversation_id=cid)
    if name == "griffin_mint":
        return econ.mint_or_budget(
            actor=str(args.get("actor", "")),
            recipient=str(args.get("recipient", "")),
            amount=int(args.get("amount", 0)),
            memo=str(args.get("memo", "")),
            conversation_id=cid,
        )
    raise ValueError(f"未知工具: {name}")


if __name__ == "__main__":
    sys.exit(serve_mcp(SERVER_INFO, TOOLS, call_tool))
