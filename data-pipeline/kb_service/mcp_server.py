#!/usr/bin/env python3
"""标准库实现的 MCP Server（stdio JSON-RPC 2.0）。

暴露 7 个工具：
  - search_gfl_lore       通用剧情 / 设定检索（FTS5 + 可选向量 + 可选重排）
  - get_character_memory  仅召回指定角色亲历记忆（防 RP 全知 OOC）
  - get_character_quotes  召回指定角色高辨识度台词风格样例
  - get_scene_text        根据 scene_id 直接取回完整小节原文与来源行号
  - list_rp_characters    列出可用的 V1.1 精写角色卡与 GFL1 Tier-1 传记角色
  - load_character_card   加载 V1.1 角色卡 JSON（无精写卡时自动用 Tier-1 档案拼装）
  - match_worldbook       按中英双语关键词触发 SillyTavern 世界书 V2 词条

支持 initialize / notifications/initialized / tools/list / tools/call / ping。
默认读取 data/kb_export/{gfl1,gfl2}_kb.db，可用环境变量 KB_DB_GFL1 / KB_DB_GFL2 覆盖。
资产根目录默认 output/，可用环境变量 KB_ASSETS_ROOT 覆盖。
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("TQDM_DISABLE", "1")

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
WORKSPACE = THIS_DIR.parent.parent

from db import KBEngine  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "gfl-kb-mcp", "version": "1.1.0"}


def _assets_root() -> Path:
    env_val = os.environ.get("KB_ASSETS_ROOT")
    if env_val:
        return Path(env_val)
    return WORKSPACE / "output"


def _db_path(game: str) -> Path:
    env_key = f"KB_DB_{game.upper()}"
    if os.environ.get(env_key):
        return Path(os.environ[env_key])
    return WORKSPACE / "data" / "kb_export" / f"{game}_kb.db"


_ENGINES: Dict[str, KBEngine] = {}
_WORLDBOOK_CACHE: Dict[str, List[Dict[str, Any]]] = {}

_CHAR_ALIASES: Dict[str, str] = {
    "45": "UMP45",
    "ump-45": "UMP45",
    "ump45": "UMP45",
    "9": "UMP9",
    "ump-9": "UMP9",
    "ump9": "UMP9",
    "416": "HK416",
    "hk-416": "HK416",
    "hk416": "HK416",
    "可露凯": "HK416",
    "g11": "G11",
    "睡鼠": "G11",
    "m4": "M4A1",
    "m4a1": "M4A1",
    "ar15": "AR15",
    "ar-15": "AR15",
    "st ar-15": "AR15",
    "15": "AR15",
    "sop2": "M4 SOPMOD II",
    "sop": "M4 SOPMOD II",
    "soppo": "M4 SOPMOD II",
    "m4sopmodii": "M4 SOPMOD II",
    "m4 sopmod ii": "M4 SOPMOD II",
    "m16": "M16A1",
    "m16a1": "M16A1",
    "16": "M16A1",
    "ro": "RO635",
    "ro635": "RO635",
}


def _norm_key(s: str) -> str:
    return re.sub(r"[\s_\-·・/]+", "", (s or "").strip().lower())


def get_engine(game: str) -> Optional[KBEngine]:
    if game in _ENGINES:
        return _ENGINES[game]
    path = _db_path(game)
    if not path.exists():
        return None
    engine = KBEngine(path)
    _ENGINES[game] = engine
    return engine


def _search(
    arguments: Dict[str, Any],
    *,
    view: Optional[str] = None,
    primary_character: Optional[str] = None,
) -> Dict[str, Any]:
    game = arguments.get("game")
    if game in (None, "", "all", "both"):
        games = ["gfl1", "gfl2"]
    elif game in ("gfl1", "gfl2"):
        games = [game]
    else:
        raise ValueError(f"不支持的 game 参数: {game}")
    query = str(arguments.get("query") or "")
    top_k = int(arguments.get("top_k") or 8)
    top_k = max(1, min(top_k, 100))
    max_timeline_order = arguments.get("max_timeline_order")
    if max_timeline_order is not None:
        max_timeline_order = int(max_timeline_order)
    use_rerank = arguments.get("use_rerank")
    if use_rerank is not None:
        use_rerank = bool(use_rerank)
    results: List[Dict[str, Any]] = []
    for g in games:
        engine = get_engine(g)
        if engine is None:
            continue
        hits = engine.search(
            query,
            view=view if view is not None else arguments.get("view"),
            category=arguments.get("category"),
            speakers=arguments.get("speakers"),
            primary_character=(
                primary_character
                if primary_character is not None
                else arguments.get("primary_character")
            ),
            max_timeline_order=max_timeline_order,
            lang=arguments.get("lang"),
            top_k=top_k,
            use_rerank=use_rerank,
        )
        results.extend(hits)
    if query.strip():
        results.sort(key=lambda x: (-float(x.get("score", 0.0)), int(x.get("timeline_order", 0))))
    else:
        results.sort(key=lambda x: (int(x.get("timeline_order", 0)), x.get("game", "")))
    results = results[:top_k]
    out: Dict[str, Any] = {"query": query, "count": len(results), "results": results}
    if view:
        out["view"] = view
    if primary_character:
        out["primary_character"] = primary_character
    if max_timeline_order is not None:
        out["max_timeline_order"] = max_timeline_order
    return out


def _load_worldbook_entries(game: str) -> List[Dict[str, Any]]:
    if game in _WORLDBOOK_CACHE:
        return _WORLDBOOK_CACHE[game]
    path = _assets_root() / "worldbook" / f"worldbook_{game}.json"
    if not path.exists():
        # 回退到工作区 data/roleplay/
        alt = WORKSPACE / "data" / "roleplay" / game / f"worldbook_{game}.json"
        if alt.exists():
            path = alt
        else:
            return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw_entries = raw.get("entries") or {}
    items: List[Dict[str, Any]] = []
    if isinstance(raw_entries, dict):
        iterable = raw_entries.values()
    elif isinstance(raw_entries, list):
        iterable = raw_entries
    else:
        iterable = []
    for ent in iterable:
        if not isinstance(ent, dict) or ent.get("disable"):
            continue
        keys = ent.get("key") if ent.get("key") is not None else ent.get("keys")
        sec_keys = (
            ent.get("keysecondary")
            if ent.get("keysecondary") is not None
            else ent.get("secondary_keys")
        )
        items.append(
            {
                "comment": str(ent.get("comment") or ""),
                "keys": [str(k) for k in (keys or []) if str(k).strip()],
                "secondary_keys": [str(k) for k in (sec_keys or []) if str(k).strip()],
                "selective": bool(ent.get("selective", False)),
                "content": str(ent.get("content") or ""),
                "order": int(ent.get("order") or 0),
                "constant": bool(ent.get("constant", False)),
                "game": game,
            }
        )
    _WORLDBOOK_CACHE[game] = items
    return items


def _find_v11_cards() -> List[Dict[str, Any]]:
    root = _assets_root() / "characters"
    cards: List[Dict[str, Any]] = []
    if not root.is_dir():
        return cards
    for path in sorted(root.rglob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            d = raw.get("data", raw) if isinstance(raw, dict) else {}
            name = str(d.get("name") or path.stem)
            squad = path.parent.name if path.parent != root else ""
            cards.append(
                {
                    "name": name,
                    "squad": squad,
                    "version": str(d.get("character_version") or "1.0"),
                    "tags": d.get("tags") or [],
                    "path": str(path),
                    "source": "v1.1_card",
                }
            )
        except Exception:
            continue
    return cards


def _list_rp_characters(
    query: str = "", include_tier1: bool = True, limit: int = 50
) -> Dict[str, Any]:
    q = (query or "").strip().lower()
    limit = max(1, min(int(limit or 50), 300))
    v11_cards = _find_v11_cards()
    filtered_cards = [
        {
            "name": c["name"],
            "squad": c["squad"],
            "version": c["version"],
            "tags": c["tags"],
            "source": c["source"],
        }
        for c in v11_cards
        if not q
        or q in c["name"].lower()
        or q in c["squad"].lower()
        or any(q in str(t).lower() for t in c["tags"])
    ]

    tier1_chars: List[Dict[str, Any]] = []
    if include_tier1:
        bio_root = _assets_root() / "biographies" / "gfl1"
        v11_norm_names = {_norm_key(c["name"]) for c in v11_cards}
        if bio_root.is_dir():
            for dpath in sorted(bio_root.iterdir()):
                if not dpath.is_dir():
                    continue
                dossier_path = dpath / "arc_dossier.json"
                if not dossier_path.exists():
                    continue
                name = dpath.name
                if q and q not in name.lower():
                    continue
                if _norm_key(name) in v11_norm_names:
                    continue
                tier1_chars.append(
                    {
                        "name": name,
                        "game": "gfl1",
                        "source": "tier1_dossier",
                    }
                )
    return {
        "query": query,
        "v11_card_count": len(filtered_cards),
        "v11_cards": filtered_cards[:limit],
        "tier1_dossier_count": len(tier1_chars),
        "tier1_dossiers": tier1_chars[: max(0, limit - len(filtered_cards))]
        if q
        else tier1_chars[: min(limit, 50)],
    }


def _load_character_card(character: str) -> Dict[str, Any]:
    raw_name = (character or "").strip()
    if not raw_name:
        raise ValueError("load_character_card 需要非空 character")
    nk = _norm_key(raw_name)
    canonical = _CHAR_ALIASES.get(raw_name.lower()) or _CHAR_ALIASES.get(nk) or raw_name
    target_nk = _norm_key(canonical)

    # 1. 优先匹配 V1.1 精写角色卡
    for card in _find_v11_cards():
        p = Path(card["path"])
        if target_nk in (_norm_key(card["name"]), _norm_key(p.stem)) or nk in (
            _norm_key(card["name"]),
            _norm_key(p.stem),
        ):
            obj = json.loads(p.read_text(encoding="utf-8"))
            d = obj.get("data", obj)
            return {
                "name": str(d.get("name") or p.stem),
                "squad": card["squad"],
                "version": str(d.get("character_version") or "1.0"),
                "source": "v1.1_card",
                "description": str(d.get("description") or ""),
                "personality": str(d.get("personality") or ""),
                "scenario": str(d.get("scenario") or ""),
                "first_mes": str(d.get("first_mes") or ""),
                "alternate_greetings": list(d.get("alternate_greetings") or []),
                "mes_example": str(d.get("mes_example") or ""),
                "system_prompt": str(d.get("system_prompt") or ""),
                "post_history_instructions": str(d.get("post_history_instructions") or ""),
                "tags": list(d.get("tags") or []),
            }

    # 2. 兜底匹配 Tier-1 档案 + 世界书条目
    bio_root = _assets_root() / "biographies" / "gfl1"
    dossier_dir: Optional[Path] = None
    if bio_root.is_dir():
        direct = bio_root / canonical
        if (direct / "arc_dossier.json").exists():
            dossier_dir = direct
        else:
            for dpath in bio_root.iterdir():
                if dpath.is_dir() and (dpath / "arc_dossier.json").exists():
                    if _norm_key(dpath.name) in (target_nk, nk):
                        dossier_dir = dpath
                        break
    if dossier_dir is not None:
        dossier = json.loads(
            (dossier_dir / "arc_dossier.json").read_text(encoding="utf-8")
        )
        wb_content = ""
        for ent in _load_worldbook_entries("gfl1"):
            if any(_norm_key(k) in (target_nk, nk, _norm_key(dossier_dir.name)) for k in ent["keys"]):
                wb_content = ent["content"]
                break
        quotes = dossier.get("representative_quotes") or []
        mes_example = "\n".join(
            f"<START>\n{{{{char}}}}：{q}" for q in quotes[:6] if str(q).strip()
        )
        return {
            "name": str(dossier.get("name_cn") or dossier_dir.name),
            "game": str(dossier.get("game") or "gfl1"),
            "source": "tier1_dossier",
            "worldbook_summary": wb_content,
            "personality_traits": dossier.get("personality_traits") or [],
            "relationships": dossier.get("relationships") or [],
            "key_turning_points": dossier.get("key_turning_points") or [],
            "stages": dossier.get("stages") or [],
            "mes_example": mes_example,
            "covered_units": dossier.get("covered_units") or [],
            "system_prompt": (
                f"你现在扮演《少女前线》中的 {dossier.get('name_cn') or dossier_dir.name}。"
                "严格遵守性格特征、人际关系与当前时间线锁（max_timeline_order），"
                "需要回忆具体经历或还原语气时，请静默调用 get_character_memory 与 get_character_quotes。"
            ),
        }

    raise ValueError(
        f"未找到角色卡或 Tier-1 档案: {character}（可先调用 list_rp_characters 查看可用角色）"
    )


def _match_worldbook(
    text: str, game: str = "gfl1", max_entries: int = 6
) -> Dict[str, Any]:
    scan = (text or "").strip()
    if not scan:
        return {"game": game, "count": 0, "entries": []}
    scan_low = scan.lower()
    games = ["gfl1", "gfl2"] if game in ("all", "both") else [game]
    max_entries = max(1, min(int(max_entries or 6), 20))

    matched: List[tuple[tuple[int, int, int], Dict[str, Any]]] = []
    for g in games:
        for ent in _load_worldbook_entries(g):
            hit_keys = [k for k in ent["keys"] if k and k.lower() in scan_low]
            if not hit_keys and not ent["constant"]:
                continue
            if ent["selective"] and ent["secondary_keys"]:
                if not any(sk.lower() in scan_low for sk in ent["secondary_keys"]):
                    continue
            # 优先级：constant > 命中词数量 > 词条 order
            rank_key = (
                1 if ent["constant"] else 0,
                len(hit_keys),
                max((len(k) for k in hit_keys), default=0),
            )
            matched.append(
                (
                    rank_key,
                    {
                        "comment": ent["comment"],
                        "matched_keys": hit_keys,
                        "keys": ent["keys"],
                        "content": ent["content"],
                        "order": ent["order"],
                        "game": ent["game"],
                    },
                )
            )
    matched.sort(key=lambda x: (-x[0][0], -x[0][1], -x[0][2], x[1]["order"]))
    entries = [m[1] for m in matched[:max_entries]]
    return {"game": game, "count": len(entries), "entries": entries}


def call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    args = arguments or {}
    if name == "search_gfl_lore":
        if not str(args.get("query") or "").strip():
            raise ValueError("search_gfl_lore 需要非空 query")
        return _search(args)
    if name == "get_character_memory":
        character = args.get("character") or args.get("primary_character")
        if not character:
            raise ValueError("get_character_memory 需要 character（角色中文规范名）")
        return _search(
            args, view="character_memory", primary_character=str(character)
        )
    if name == "get_character_quotes":
        character = args.get("character") or args.get("primary_character")
        if not character:
            raise ValueError("get_character_quotes 需要 character（角色中文规范名）")
        return _search(
            args, view="character_style", primary_character=str(character)
        )
    if name == "get_scene_text":
        scene_id = str(args.get("scene_id") or "").strip()
        if not scene_id:
            raise ValueError("get_scene_text 需要非空 scene_id")
        fmt = str(args.get("format") or "norm")
        game = args.get("game")
        if not game and ":" in scene_id:
            prefix = scene_id.split(":", 1)[0]
            if prefix in ("gfl1", "gfl2"):
                game = prefix
        target_games = [game] if game in ("gfl1", "gfl2") else ["gfl1", "gfl2"]
        for g in target_games:
            engine = get_engine(g)
            if engine is None:
                continue
            res = engine.get_scene_text(scene_id, fmt=fmt)
            if res is not None:
                return res
        raise ValueError(f"未找到小节原文: {scene_id}")
    if name == "list_rp_characters":
        return _list_rp_characters(
            query=str(args.get("query") or ""),
            include_tier1=bool(args.get("include_tier1", True)),
            limit=int(args.get("limit") or 50),
        )
    if name == "load_character_card":
        return _load_character_card(str(args.get("character") or ""))
    if name == "match_worldbook":
        return _match_worldbook(
            text=str(args.get("text") or ""),
            game=str(args.get("game") or "gfl1"),
            max_entries=int(args.get("max_entries") or 6),
        )
    raise ValueError(f"未知工具: {name}")


TOOLS = [
    {
        "name": "search_gfl_lore",
        "description": (
            "检索《少女前线》GFL1/GFL2 全剧情与设定切片。支持按 game、view、"
            "category、speakers、primary_character、max_timeline_order（防剧透）过滤。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词或自然语言问题"},
                "game": {
                    "type": "string",
                    "enum": ["gfl1", "gfl2", "all"],
                    "description": "默认 all（同时查两个库）",
                },
                "view": {
                    "type": "string",
                    "enum": ["story", "character_memory", "character_style", "summary"],
                },
                "category": {"type": "string"},
                "speakers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "命中说话人包含指定角色",
                },
                "primary_character": {"type": "string"},
                "max_timeline_order": {
                    "type": "integer",
                    "description": "防剧透时间锁，仅返回 timeline_order <= 该值",
                },
                "lang": {"type": "string", "default": "cn"},
                "top_k": {"type": "integer", "default": 8},
                "use_rerank": {"type": "boolean", "description": "是否启用本地 Cross-Encoder 重排（默认跟随服务端配置）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_character_memory",
        "description": (
            "仅召回指定角色亲历的 character_memory 记忆切片，"
            "用于角色扮演时防止全知视角 OOC。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "character": {"type": "string", "description": "角色中文规范名，如 莱妮"},
                "query": {"type": "string", "default": "", "description": "可选检索词；留空按时间线返回"},
                "game": {"type": "string", "enum": ["gfl1", "gfl2", "all"]},
                "max_timeline_order": {"type": "integer"},
                "top_k": {"type": "integer", "default": 8},
                "use_rerank": {"type": "boolean"},
            },
            "required": ["character"],
        },
    },
    {
        "name": "get_character_quotes",
        "description": "召回指定角色的高辨识度台词风格样例（character_style）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "character": {"type": "string", "description": "角色中文规范名"},
                "query": {"type": "string", "default": ""},
                "game": {"type": "string", "enum": ["gfl1", "gfl2", "all"]},
                "max_timeline_order": {"type": "integer"},
                "top_k": {"type": "integer", "default": 8},
                "use_rerank": {"type": "boolean"},
            },
            "required": ["character"],
        },
    },
    {
        "name": "get_scene_text",
        "description": (
            "根据 scene_id 直接从单文件 SQLite 中取回完整小节原文与原始 TXT 来源行号。"
            "常与 search_gfl_lore(view='summary') 配合实现“先查梗概 → 秒取原文”。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene_id": {"type": "string", "description": "例如 gfl1:g1-ep-1:011 或 gfl2:g2-main-2:000"},
                "game": {"type": "string", "enum": ["gfl1", "gfl2"]},
                "format": {"type": "string", "enum": ["norm", "raw", "both"], "default": "norm"},
            },
            "required": ["scene_id"],
        },
    },
    {
        "name": "list_rp_characters",
        "description": "列出可用的 V1.1 精写角色卡（AR 小队、404 小队）与 239 位 GFL1 Tier-1 传记档案角色。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": "", "description": "可选过滤关键词"},
                "include_tier1": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "load_character_card",
        "description": (
            "加载指定角色的 V1.1 角色卡（含人设、原著台词范例、备选开场白、防剧透系统提示）；"
            "若暂无精写卡但存在 GFL1 Tier-1 传记档案，自动拼装即用人设包。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "character": {"type": "string", "description": "角色名或常用简称，如 UMP45、45、M4A1、SOP2、格琳娜"},
            },
            "required": ["character"],
        },
    },
    {
        "name": "match_worldbook",
        "description": (
            "扫描对话文本并按中英双语关键词匹配 SillyTavern 世界书 V2 词条，"
            "返回最相关的简明世界观与人物设定（防撑爆上下文）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "需要扫描的当前对话文本"},
                "game": {"type": "string", "enum": ["gfl1", "gfl2", "all"], "default": "gfl1"},
                "max_entries": {"type": "integer", "default": 6},
            },
            "required": ["text"],
        },
    },
]


def handle_message(msg: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    method = msg.get("method")
    req_id = msg.get("id")
    is_notification = "id" not in msg or req_id is None

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        }
        return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return (
            None
            if is_notification
            else {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        )
    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            output = call_tool(str(tool_name), arguments)
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(output, ensure_ascii=False),
                    }
                ],
                "isError": False,
            }
        except Exception as exc:
            result = {
                "content": [{"type": "text", "text": f"工具调用失败: {exc}"}],
                "isError": True,
            }
        return (
            None
            if is_notification
            else {"jsonrpc": "2.0", "id": req_id, "result": result}
        )
    if method == "shutdown":
        return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "exit":
        raise SystemExit(0)
    if method is None:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    if is_notification:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _write_response(response: Dict[str, Any], framed: bool) -> None:
    payload = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
    if framed:
        data = payload.encode("utf-8")
        sys.stdout.buffer.write(
            f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data
        )
    else:
        sys.stdout.write(payload + "\n")
    sys.stdout.flush()


def serve_stdio() -> int:
    stdin = sys.stdin.buffer
    framed_mode = False
    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        framed = False
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            framed_mode = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                header = stdin.readline()
                if not header or header in (b"\r\n", b"\n"):
                    break
            body = stdin.read(length)
            if not body:
                break
            raw = body.decode("utf-8", errors="replace")
        else:
            raw = stripped.decode("utf-8", errors="replace")
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            _write_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
                framed,
            )
            continue
        try:
            response = handle_message(msg)
        except SystemExit:
            break
        if response is not None:
            _write_response(response, framed or framed_mode)
    for engine in _ENGINES.values():
        engine.close()
    return 0


if __name__ == "__main__":
    sys.exit(serve_stdio())
