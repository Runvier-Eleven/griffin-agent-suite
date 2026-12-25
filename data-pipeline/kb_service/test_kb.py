#!/usr/bin/env python3
"""知识库自动化冒烟测试（仅 Python 3 标准库）。

覆盖：
  1. gfl1_kb.db / gfl2_kb.db 存在且 3 种 view 均有数据；
  2. 关键词检索命中（GFL1: UMP45/格琳/M4A1/404；GFL2: 莱妮/艾莫号/帕拉蒂斯/指挥官）；
  3. character_memory 角色隔离过滤；
  4. max_timeline_order 防剧透时间锁；
  5. 增量幂等入库可由 ingest 保证（此处校验 DB schema/视图）；
  6. mcp_server.py stdio JSON-RPC 握手 + tools/call。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
WORKSPACE = THIS_DIR.parent.parent
EXPORT_DIR = WORKSPACE / "data" / "kb_export"

from db import KBEngine  # noqa: E402


RESULTS: List[Tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)


def snippet(text: str, keyword: str, radius: int = 70) -> str:
    flat = text.replace("\n", " ⏎ ")
    if keyword:
        idx = flat.lower().find(keyword.lower())
        if idx >= 0:
            start = max(0, idx - radius)
            end = min(len(flat), idx + len(keyword) + radius)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(flat) else ""
            return prefix + flat[start:end] + suffix
    return flat[: radius * 2] + ("…" if len(flat) > radius * 2 else "")


def anchor_line(text: str) -> str:
    return text.split("\n", 1)[0]


def show_hit(label: str, hit: Dict[str, Any], keyword: str = "") -> None:
    print(f"  - {label}: game={hit['game']} view={hit['view']} "
          f"category={hit['category']} timeline={hit['timeline_order']} "
          f"primary={hit['primary_character']!r} score={hit['score']:.5f}")
    print(f"    锚点头: {anchor_line(hit['text'])}")
    print(f"    命中片段: {snippet(hit['text'], keyword)}")


def db_path(game: str) -> Path:
    return EXPORT_DIR / f"{game}_kb.db"


def test_databases() -> None:
    print("\n=== 1. 数据库文件与 3 类 view 检查 ===")
    engines = {}
    for game in ("gfl1", "gfl2"):
        path = db_path(game)
        if not path.exists():
            record(f"{game}_kb.db 存在", False, f"缺失: {path}")
            continue
        engine = KBEngine(path)
        engines[game] = engine
        health = engine.health()
        print(
            f"  {game}: path={path} size={path.stat().st_size:,} B "
            f"chunks={health['chunk_count']:,} views={health['views']} "
            f"has_vectors={health['has_vectors']}"
        )
        record(
            f"{game}_kb.db 存在且可读",
            health["chunk_count"] > 0,
            f"chunks={health['chunk_count']}",
        )
        for view in ("story", "character_memory", "character_style"):
            cnt = int(health["views"].get(view, 0))
            record(
                f"{game} view={view} 非空",
                cnt > 0,
                f"count={cnt}",
            )
    for engine in engines.values():
        engine.close()


def test_keyword_search() -> None:
    print("\n=== 2. 关键词检索实测 ===")
    cases = {
        "gfl1": ["UMP45", "格琳", "M4A1", "404"],
        "gfl2": ["莱妮", "艾莫号", "帕拉蒂斯", "指挥官"],
    }
    engines = {g: KBEngine(db_path(g)) for g in ("gfl1", "gfl2")}
    try:
        for game, terms in cases.items():
            engine = engines[game]
            for term in terms:
                hits = engine.search(term, game=game, top_k=3)
                ok = len(hits) > 0 and any(
                    term.lower() in h["text"].lower() for h in hits
                )
                record(
                    f"{game} 关键词检索 {term}",
                    ok,
                    f"hits={len(hits)}",
                )
                if hits:
                    show_hit(f"{game} 查询 {term} TOP1", hits[0], term)
    finally:
        for engine in engines.values():
            engine.close()


def test_memory_isolation() -> None:
    print("\n=== 3. character_memory 角色隔离过滤 ===")
    cases = [("gfl1", "M4A1"), ("gfl2", "莱妮")]
    for game, character in cases:
        with KBEngine(db_path(game)) as engine:
            hits = engine.search_character_memory(
                character, query=character, top_k=5
            )
            if not hits:
                hits = engine.search_character_memory(character, query="", top_k=5)
            all_ok = bool(hits) and all(
                h["primary_character"] == character
                and h["view"] == "character_memory"
                for h in hits
            )
            record(
                f"{game} memory 隔离 {character}",
                all_ok,
                f"returned={len(hits)} unique_primary="
                f"{sorted({h['primary_character'] for h in hits})}",
            )
            if hits:
                show_hit(f"{game} 记忆 {character} TOP1", hits[0], character)


def test_timeline_lock() -> None:
    print("\n=== 4. max_timeline_order 防剧透时间锁 ===")
    cases = [("gfl1", "M4A1", 100), ("gfl2", "指挥官", 100)]
    for game, query, limit in cases:
        with KBEngine(db_path(game)) as engine:
            hits = engine.search(
                query, game=game, max_timeline_order=limit, top_k=10
            )
            all_ok = bool(hits) and all(
                int(h["timeline_order"]) <= limit for h in hits
            )
            record(
                f"{game} timeline <= {limit} ({query})",
                all_ok,
                f"returned={len(hits)} max_order="
                f"{max((h['timeline_order'] for h in hits), default=None)}",
            )
            if hits:
                show_hit(f"{game} 时间锁 {query} TOP1", hits[0], query)


def test_mcp_stdio() -> None:
    print("\n=== 5. MCP Server stdio JSON-RPC 握手与 tools/call ===")
    server = THIS_DIR / "mcp_server.py"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-kb", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "search_gfl_lore",
                "arguments": {"query": "UMP45", "game": "gfl1", "top_k": 2},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "get_character_memory",
                "arguments": {"character": "莱妮", "game": "gfl2", "top_k": 2},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "get_character_quotes",
                "arguments": {"character": "莱妮", "game": "gfl2", "top_k": 2},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "get_scene_text",
                "arguments": {"scene_id": "gfl1:g1-ep-1:011", "format": "norm"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "list_rp_characters",
                "arguments": {"query": "", "limit": 20},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "load_character_card",
                "arguments": {"character": "45"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "match_worldbook",
                "arguments": {"text": "蝴蝶事件与帕拉蒂斯", "game": "gfl1", "max_entries": 4},
            },
        },
    ]
    input_text = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(server)],
        input=input_text,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(WORKSPACE),
    )
    print(f"  MCP 进程退出码: {proc.returncode}")
    if proc.stderr.strip():
        print(f"  MCP stderr 摘要: {proc.stderr.strip()[:300]}")
    responses: Dict[int, Dict[str, Any]] = {}
    parse_ok = True
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    for ln in lines:
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            parse_ok = False
            continue
        if obj.get("id") is not None:
            responses[int(obj["id"])] = obj
    record(
        "MCP stdio 输出均为合法 JSON-RPC",
        proc.returncode == 0 and parse_ok and len(responses) >= 5,
        f"responses={len(responses)}",
    )

    init = responses.get(1, {})
    init_result = init.get("result") or {}
    record(
        "MCP initialize 握手",
        init.get("jsonrpc") == "2.0"
        and bool(init_result.get("protocolVersion"))
        and bool(init_result.get("serverInfo", {}).get("name")),
        f"protocolVersion={init_result.get('protocolVersion')} "
        f"serverInfo={init_result.get('serverInfo')}",
    )

    tools_resp = responses.get(2, {})
    tool_names = [
        t.get("name") for t in (tools_resp.get("result") or {}).get("tools", [])
    ]
    expected = {
        "search_gfl_lore",
        "get_character_memory",
        "get_character_quotes",
        "get_scene_text",
        "list_rp_characters",
        "load_character_card",
        "match_worldbook",
    }
    record(
        "MCP tools/list 暴露 7 个工具",
        expected.issubset(set(tool_names)),
        f"tools={tool_names}",
    )

    search_resp = responses.get(3, {})
    search_ok = False
    search_detail = ""
    try:
        content = search_resp["result"]["content"][0]["text"]
        payload = json.loads(content)
        hits = payload.get("results") or []
        search_ok = len(hits) > 0 and hits[0].get("game") == "gfl1"
        search_detail = f"count={payload.get('count')} top_chunk={hits[0]['chunk_id'] if hits else None}"
    except Exception as exc:
        search_detail = f"解析失败: {exc}"
    record("MCP tools/call search_gfl_lore", search_ok, search_detail)

    mem_resp = responses.get(4, {})
    mem_ok = False
    mem_detail = ""
    try:
        payload = json.loads(mem_resp["result"]["content"][0]["text"])
        hits = payload.get("results") or []
        mem_ok = bool(hits) and all(
            h.get("primary_character") == "莱妮"
            and h.get("view") == "character_memory"
            for h in hits
        )
        mem_detail = f"count={payload.get('count')} primary={sorted({h.get('primary_character') for h in hits})}"
    except Exception as exc:
        mem_detail = f"解析失败: {exc}"
    record("MCP tools/call get_character_memory", mem_ok, mem_detail)

    quote_resp = responses.get(5, {})
    quote_ok = False
    quote_detail = ""
    try:
        payload = json.loads(quote_resp["result"]["content"][0]["text"])
        hits = payload.get("results") or []
        quote_ok = bool(hits) and all(
            h.get("primary_character") == "莱妮"
            and h.get("view") == "character_style"
            for h in hits
        )
        quote_detail = f"count={payload.get('count')}"
    except Exception as exc:
        quote_detail = f"解析失败: {exc}"
    record("MCP tools/call get_character_quotes", quote_ok, quote_detail)

    scene_resp = responses.get(6, {})
    scene_ok = False
    scene_detail = ""
    try:
        payload = json.loads(scene_resp["result"]["content"][0]["text"])
        scene_ok = (
            payload.get("scene_id") == "gfl1:g1-ep-1:011"
            and bool(payload.get("text"))
            and bool(payload.get("start_line"))
            and bool(payload.get("end_line"))
        )
        scene_detail = f"scene_id={payload.get('scene_id')} lines={payload.get('start_line')}-{payload.get('end_line')} chars={len(payload.get('text') or '')}"
    except Exception as exc:
        scene_detail = f"解析失败: {exc}"
    record("MCP tools/call get_scene_text", scene_ok, scene_detail)

    list_resp = responses.get(7, {})
    list_ok = False
    list_detail = ""
    try:
        payload = json.loads(list_resp["result"]["content"][0]["text"])
        list_ok = int(payload.get("v11_card_count", 0)) >= 9 and int(payload.get("tier1_dossier_count", 0)) >= 200
        list_detail = f"v11={payload.get('v11_card_count')} tier1={payload.get('tier1_dossier_count')}"
    except Exception as exc:
        list_detail = f"解析失败: {exc}"
    record("MCP tools/call list_rp_characters", list_ok, list_detail)

    card_resp = responses.get(8, {})
    card_ok = False
    card_detail = ""
    try:
        payload = json.loads(card_resp["result"]["content"][0]["text"])
        card_ok = payload.get("name") == "UMP45" and payload.get("source") == "v1.1_card" and bool(payload.get("description"))
        card_detail = f"name={payload.get('name')} source={payload.get('source')} desc_len={len(payload.get('description') or '')}"
    except Exception as exc:
        card_detail = f"解析失败: {exc}"
    record("MCP tools/call load_character_card(45)", card_ok, card_detail)

    wb_resp = responses.get(9, {})
    wb_ok = False
    wb_detail = ""
    try:
        payload = json.loads(wb_resp["result"]["content"][0]["text"])
        entries = payload.get("entries") or []
        wb_ok = len(entries) > 0 and all(bool(e.get("content")) for e in entries)
        wb_detail = f"count={payload.get('count')} top={[e.get('comment') for e in entries[:2]]}"
    except Exception as exc:
        wb_detail = f"解析失败: {exc}"
    record("MCP tools/call match_worldbook", wb_ok, wb_detail)


def test_summary_and_scene_linkage() -> None:
    print("\n=== 6. summary 视图与 scene_id 原文直取联查 ===")
    for game, q, sid in (
        ("gfl1", "蝎式", "gfl1:g1-ep-1:011"),
        ("gfl2", "爵士", "gfl2:g2-main-2:000"),
    ):
        db = KBEngine(db_path(game))
        hits = db.search(q, view="summary", top_k=3)
        ok_sum = bool(hits) and all(h.get("view") == "summary" for h in hits)
        top = hits[0] if hits else {}
        record(
            f"{game} view=summary 检索 {q}",
            ok_sum,
            f"hits={len(hits)} top_scene={top.get('scene_id')} lines={top.get('start_line')}-{top.get('end_line')}",
        )
        sc = db.get_scene_text(sid, fmt="both")
        ok_sc = (
            sc is not None
            and sc.get("scene_id") == sid
            and bool(sc.get("text_raw"))
            and bool(sc.get("text_norm"))
            and bool(sc.get("start_line"))
        )
        record(
            f"{game} get_scene_text({sid})",
            ok_sc,
            f"lines={sc.get('start_line')}-{sc.get('end_line')} raw_chars={len(sc.get('text_raw') or '')}" if sc else "None",
        )
        db.close()


def main() -> int:
    t0 = time.time()
    print("=== GFL 知识库冒烟测试开始 ===")
    test_databases()
    test_keyword_search()
    test_memory_isolation()
    test_timeline_lock()
    test_mcp_stdio()
    test_summary_and_scene_linkage()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n=== 测试汇总: {passed}/{len(RESULTS)} 通过, {failed} 失败, "
          f"用时 {time.time() - t0:.2f}s ===")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {name} — {detail}")
    if failed == 0:
        print("ALL TESTS PASSED")
        return 0
    print("SOME TESTS FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
