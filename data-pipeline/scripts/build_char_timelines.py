#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Layer 2B (Project & Reduce by Character): 独立角色经历线。

Stage A: 纯程序零成本投影 section_summaries -> timeline_raw.jsonl + biography_auto.md
Stage B: 对 Tier 1 核心角色（或 --characters 指定）调用 opencode 合成
         biography.md 与 arc_dossier.json。

所有 LLM 调用均经过本机 `opencode run --auto --archived --format default`
并通过 stdin 传入 prompt。仅依赖 Python 3 标准库。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
DATA_DIR = WORKSPACE / "data"
IR_DIR = DATA_DIR / "ir"
SUM_DIR = DATA_DIR / "summaries"
CHAR_DIR = DATA_DIR / "characters"

GAMES = ("gfl1", "gfl2")
DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
RETRY_MAX = 2
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s or "")


def extract_json(text: str) -> Any:
    text = strip_ansi(text).strip()
    if not text:
        raise ValueError("空输出")
    candidates = [text]
    for m in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.S):
        candidates.insert(0, m.group(1).strip())
    decoder = json.JSONDecoder()
    for cand in candidates:
        try:
            return json.loads(cand)
        except Exception:
            pass
        for i, ch in enumerate(cand):
            if ch in "{[":
                try:
                    obj, _ = decoder.raw_decode(cand[i:])
                    return obj
                except Exception:
                    continue
    raise ValueError(f"无法解析 JSON: {text[:300]}")


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls = 0
        self.call_seconds = 0.0
        self.call_failures = 0
        self.success_chars = 0
        self.failed_chars = 0
        self.max_call_seconds = 0.0
        self.min_call_seconds: float | None = None

    def record_call(self, seconds: float, ok: bool) -> None:
        with self.lock:
            self.calls += 1
            self.call_seconds += seconds
            self.max_call_seconds = max(self.max_call_seconds, seconds)
            self.min_call_seconds = (
                seconds if self.min_call_seconds is None else min(self.min_call_seconds, seconds)
            )
            if not ok:
                self.call_failures += 1


class LLMClient:
    def __init__(self, model: str, timeout: int, stats: Stats) -> None:
        self.model = model
        self.timeout = timeout
        self.stats = stats

    def call_once(self, prompt: str) -> str:
        cmd = [
            "opencode", "run", "--auto", "--archived", "--format", "default",
            "-m", self.model,
        ]
        t0 = time.monotonic()
        ok = False
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=self.timeout,
                cwd=str(WORKSPACE),
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"opencode exit {proc.returncode}: {strip_ansi(proc.stderr)[:500]}"
                )
            out = strip_ansi(proc.stdout).strip()
            if not out:
                raise RuntimeError(f"opencode 空输出: {strip_ansi(proc.stderr)[:500]}")
            ok = True
            return out
        finally:
            self.stats.record_call(time.monotonic() - t0, ok)

    def call_text(self, prompt: str) -> str:
        last_err: Exception | None = None
        for attempt in range(RETRY_MAX + 1):
            try:
                return self.call_once(prompt)
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt < RETRY_MAX:
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"重试 {RETRY_MAX} 次后仍失败: {last_err}")


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def append_jsonl(handle, lock: threading.Lock, obj: dict) -> None:
    with lock:
        handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
        handle.flush()


def safe_str(v: Any, default: str = "") -> str:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip()
    return str(v).strip()


def safe_dir_name(name: str) -> str:
    name = safe_str(name)
    name = re.sub(r"[\\/]+", "_", name)
    name = name.replace("..", "_").strip()
    return name or "_unknown"


def write_if_changed(path: Path, content: str) -> bool:
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except Exception:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def load_index(game: str) -> list[dict]:
    p = CHAR_DIR / game / "_index.json"
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else data.get("characters", [])


def resolve_char_dir(game: str, name: str, index_by_name: dict[str, dict]) -> str:
    entry = index_by_name.get(name)
    if entry and entry.get("dir_name"):
        return entry["dir_name"]
    return safe_dir_name(name)


def stage_a_project(game: str, chars_root: Path) -> tuple[list[str], dict[str, int]]:
    """零成本投影：返回 (有经历线的角色目录名列表, 每角色条数)。"""
    sec_path = SUM_DIR / game / "section_summaries.jsonl"
    sections = load_jsonl(sec_path)
    index = load_index(game)
    index_by_name: dict[str, dict] = {}
    for e in index:
        if e.get("name_cn"):
            index_by_name[e["name_cn"]] = e
        if e.get("dir_name"):
            index_by_name.setdefault(e["dir_name"], e)

    # 加载原始 TXT 精确行号映射（若存在）
    source_map_path = IR_DIR / game / "scene_source_map.json"
    source_map: dict[str, dict] = {}
    if source_map_path.exists():
        source_map = json.loads(source_map_path.read_text(encoding="utf-8"))

    # char_name -> entries
    per_char: dict[str, list[dict]] = {}
    covered_units: dict[str, set[str]] = {}
    for sec in sections:
        ca = sec.get("character_actions") or {}
        if not isinstance(ca, dict):
            continue
        rels = sec.get("relations") or []
        sid = safe_str(sec.get("scene_id"))
        src_info = source_map.get(sid) or {}
        src_rel = safe_str(sec.get("source_rel_path") or src_info.get("source_rel_path"))
        start_line = sec.get("start_line") or src_info.get("start_line")
        end_line = sec.get("end_line") or src_info.get("end_line")
        for char_name, action in ca.items():
            name = safe_str(char_name)
            act = safe_str(action)
            if not name or not act:
                continue
            char_rels = []
            if isinstance(rels, list):
                for r in rels:
                    if not isinstance(r, dict):
                        continue
                    pair = r.get("pair") or []
                    if isinstance(pair, list) and name in [safe_str(x) for x in pair]:
                        char_rels.append(r)
            entry = {
                "scene_id": sid,
                "unit_id": sec.get("unit_id", ""),
                "unit_title": sec.get("unit_title", ""),
                "section_title": sec.get("section_title", ""),
                "timeline_order": int(sec.get("timeline_order", 0)),
                "location": sec.get("location", ""),
                "summary": sec.get("summary", ""),
                "action": act,
                "relations": char_rels,
                "_section_index": int(sec.get("section_index", 0)),
            }
            if src_rel and start_line and end_line:
                entry["source_rel_path"] = src_rel
                entry["start_line"] = int(start_line)
                entry["end_line"] = int(end_line)
            per_char.setdefault(name, []).append(entry)
            covered_units.setdefault(name, set()).add(safe_str(sec.get("unit_id")))

    projected: list[str] = []
    counts: dict[str, int] = {}
    for name in sorted(per_char):
        entries = sorted(
            per_char[name],
            key=lambda e: (e["timeline_order"], e["_section_index"], e["scene_id"]),
        )
        for e in entries:
            e.pop("_section_index", None)
        dir_name = resolve_char_dir(game, name, index_by_name)
        cdir = chars_root / dir_name
        cdir.mkdir(parents=True, exist_ok=True)
        raw_path = cdir / "timeline_raw.jsonl"
        content = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
        write_if_changed(raw_path, content)

        # biography_auto.md 基线
        lines = [
            f"# {name} · 自动投影经历线（{game}）",
            "",
            f"> 零成本程序投影，仅覆盖当前已汇总小节；共 {len(entries)} 条记录，"
            f"涉及单元：{', '.join(sorted(covered_units[name]))}。",
            "",
            "## 经历条目",
            "",
        ]
        cur_unit = None
        for e in entries:
            if e["unit_id"] != cur_unit:
                cur_unit = e["unit_id"]
                lines.append(f"### {e['unit_title']}（`{e['unit_id']}`）")
                lines.append("")
            if e.get("source_rel_path") and e.get("start_line") and e.get("end_line"):
                src_abs = f"{WORKSPACE}/{e['source_rel_path']}"
                sid_disp = (
                    f"[{e['scene_id']}](file://{src_abs}"
                    f"#L{e['start_line']}-L{e['end_line']})"
                )
            else:
                sid_disp = f"`{e['scene_id']}`"
            lines.append(
                f"- **[{e['timeline_order']}] {e['section_title']}**"
                f"（{sid_disp}，地点：{e['location'] or '未明确'}）"
            )
            lines.append(f"  - 行为：{e['action']}")
            lines.append(f"  - 小节梗概：{e['summary']}")
            if e["relations"]:
                rt = []
                for r in e["relations"]:
                    pair = r.get("pair") or []
                    rt.append(f"{'/'.join(map(str, pair))}：{r.get('note', '')}")
                lines.append("  - 关系：" + "；".join(rt))
        bio_auto = "\n".join(lines).rstrip() + "\n"
        write_if_changed(cdir / "biography_auto.md", bio_auto)
        projected.append(dir_name)
        counts[dir_name] = len(entries)
    return projected, counts


CHAR_PROMPT_HEADER = """你是《少女前线》/《少女前线2：追放》的严谨角色档案撰写者。
请仅依据下面提供的 `timeline_raw` 经历条目（以及少量同范围的代表性原话候选），
为指定角色撰写个人经历线传记与结构化档案。

硬性要求：
1. 严格只依据所给条目！当前只有这些已汇总章节；禁止编造、禁止补充未给出的剧情，
   禁止剧透未汇总的后续章节，禁止同人二创设定。
2. biography 必须为完整 Markdown 文档，至少包含以下四个二级标题：
   ## 分阶段个人经历线
   ## 性格与成长弧光
   ## 核心人物关系网
   ## 代表原话
   其中经历线按时间顺序分阶段叙述；关系网只写条目中出现过的关系；代表原话仅可选用
   下方"代表性原话候选"中的原话并标注来源，不得杜撰台词。
3. arc_dossier 为结构化 JSON，必须包含且仅使用以下顶层字段：
   name_cn (字符串), game (字符串),
   stages (数组，元素为 {"stage": "阶段名", "units": ["unit_id"], "summary": "..."}),
   personality_traits (字符串数组),
   relationships (数组，元素为 {"character": "对方", "relation": "...", "note": "..."}),
   key_turning_points (字符串数组),
   representative_quotes (数组，元素为 {"quote": "原话", "source": "unit_title · section_title"}),
   covered_units (字符串数组，列出所有依据的 unit_id)
4. 请严格按以下两个标记输出（标记单独成行），不要在标记外输出解释文字：
===BIOGRAPHY_MD===
（此处为完整 Markdown 传记正文）
===ARC_DOSSIER_JSON===
（此处为合法 JSON 对象，不要代码围栏）
"""


def select_quotes(cdir: Path, covered_scene_ids: set[str], covered_units: set[str],
                  max_quotes: int = 8) -> list[dict]:
    speeches = load_jsonl(cdir / "speeches.jsonl")
    if not speeches:
        return []
    in_scope = [
        s for s in speeches
        if safe_str(s.get("scene_id")) in covered_scene_ids
        or safe_str(s.get("unit_id")) in covered_units
    ]
    # 严格限制在当前已覆盖 scene 或 unit 内
    pool = []
    seen = set()
    for s in in_scope:
        text = safe_str(s.get("utterance_norm")) or safe_str(s.get("utterance_raw"))
        if not text:
            continue
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > 220:
            text = text[:220] + "…"
        if text in seen:
            continue
        seen.add(text)
        pool.append(
            {
                "quote": text,
                "source": f"{safe_str(s.get('unit_title_raw'))} · "
                          f"{safe_str(s.get('section_title_raw'))}".strip(" ·"),
                "unit_id": safe_str(s.get("unit_id")),
                "scene_id": safe_str(s.get("scene_id")),
            }
        )
    if not pool:
        return []
    if len(pool) <= max_quotes:
        return pool
    # 均匀抽样
    step = (len(pool) - 1) / (max_quotes - 1) if max_quotes > 1 else 0
    idxs = sorted({int(round(i * step)) for i in range(max_quotes)})
    return [pool[i] for i in idxs]


def build_char_prompt(name: str, game: str, entries: list[dict], quotes: list[dict]) -> str:
    covered_units = sorted({safe_str(e.get("unit_id")) for e in entries if e.get("unit_id")})
    lines = [
        f"角色名：{name}",
        f"作品：{game}",
        f"已覆盖单元：{', '.join(covered_units)}",
        f"经历条目数：{len(entries)}",
        "",
        "### timeline_raw 经历条目（按时间顺序）",
    ]
    for i, e in enumerate(entries, 1):
        rel_txt = ""
        if e.get("relations"):
            rel_txt = "；".join(
                f"{'/'.join(map(str, r.get('pair') or []))}：{r.get('note', '')}"
                for r in e["relations"] if isinstance(r, dict)
            )
        lines.append(
            f"\n[{i}] scene_id={e.get('scene_id')} | unit={e.get('unit_id')} "
            f"({e.get('unit_title')}) · {e.get('section_title')} | "
            f"timeline_order={e.get('timeline_order')} | 地点={e.get('location')}"
        )
        lines.append(f"行为：{e.get('action')}")
        lines.append(f"小节梗概：{e.get('summary')}")
        if rel_txt:
            lines.append(f"关系：{rel_txt}")
    lines.append("")
    lines.append("### 代表性原话候选（仅可从中选用）")
    if quotes:
        for q in quotes:
            lines.append(
                f"- 「{q['quote']}」 —— {q['source']}（unit_id={q['unit_id']}）"
            )
    else:
        lines.append("（当前已汇总小节的 speeches 中未找到候选原话，可在代表原话章节说明暂无，不得编造。）")
    lines.append("")
    lines.append(
        f"请现在为角色「{name}」输出 ===BIOGRAPHY_MD=== 与 ===ARC_DOSSIER_JSON===。"
        "所有内容必须来自以上材料，并确保 covered_units 仅包含以上已覆盖单元。"
    )
    return CHAR_PROMPT_HEADER + "\n".join(lines)


def parse_char_output(text: str) -> tuple[str, dict]:
    clean = strip_ansi(text)
    bio = ""
    dossier_text = ""
    if "===BIOGRAPHY_MD===" in clean and "===ARC_DOSSIER_JSON===" in clean:
        before, rest = clean.split("===BIOGRAPHY_MD===", 1)
        bio, dossier_text = rest.split("===ARC_DOSSIER_JSON===", 1)
    elif "===ARC_DOSSIER_JSON===" in clean:
        bio, dossier_text = clean.split("===ARC_DOSSIER_JSON===", 1)
        # 去掉可能残留的标记行
        bio = bio.replace("===BIOGRAPHY_MD===", "")
    else:
        # 兜底：尝试整体解析为 JSON（可能含 biography_md/arc_dossier 字段）
        obj = extract_json(clean)
        if isinstance(obj, dict) and ("arc_dossier" in obj or "biography_md" in obj):
            bio = safe_str(obj.get("biography_md") or obj.get("biography"))
            dossier = obj.get("arc_dossier") or obj.get("dossier") or obj
            return bio, dossier
        raise ValueError("输出缺少 ===BIOGRAPHY_MD=== / ===ARC_DOSSIER_JSON=== 标记")
    bio = bio.strip()
    # 去掉围栏
    bio = re.sub(r"^```(?:markdown|md)?\s*\n", "", bio)
    bio = re.sub(r"\n```\s*$", "", bio)
    if len(bio) < 50:
        raise ValueError("biography 内容过短或为空")
    dossier = extract_json(dossier_text)
    if isinstance(dossier, list):
        dossier = dossier[0] if dossier else {}
    if not isinstance(dossier, dict):
        raise ValueError("arc_dossier 不是 JSON 对象")
    return bio, dossier


def normalize_dossier(dossier: dict, name: str, game: str, entries: list[dict]) -> dict:
    def as_list(v: Any) -> list:
        if v is None:
            return []
        if isinstance(v, list):
            return v
        return [v]

    stages_raw = as_list(dossier.get("stages"))
    stages = []
    for x in stages_raw:
        if isinstance(x, dict):
            stages.append(x)
        elif safe_str(x):
            stages.append({"stage": safe_str(x), "units": [], "summary": ""})
    traits = [safe_str(x) for x in as_list(dossier.get("personality_traits")) if safe_str(x)]
    rels = []
    for x in as_list(dossier.get("relationships")):
        if isinstance(x, dict):
            rels.append(x)
        elif safe_str(x):
            rels.append({"character": safe_str(x), "relation": "", "note": ""})
    turning = []
    for x in as_list(dossier.get("key_turning_points")):
        if x is None:
            continue
        if isinstance(x, str):
            if x.strip():
                turning.append(x.strip())
        else:
            turning.append(json.dumps(x, ensure_ascii=False))
    quotes = []
    for x in as_list(dossier.get("representative_quotes")):
        if isinstance(x, dict):
            quotes.append(
                {
                    "quote": safe_str(x.get("quote")),
                    "source": safe_str(x.get("source")),
                }
            )
        elif safe_str(x):
            quotes.append({"quote": safe_str(x), "source": ""})
    covered_units = sorted(
        {safe_str(e.get("unit_id")) for e in entries if e.get("unit_id")}
    )
    return {
        "name_cn": name,
        "game": game,
        "stages": stages,
        "personality_traits": traits,
        "relationships": rels,
        "key_turning_points": turning,
        "representative_quotes": quotes,
        "covered_units": covered_units,
    }


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Layer 2B: 角色经历线与档案")
    p.add_argument("--game", choices=["gfl1", "gfl2", "all"], default="all")
    p.add_argument(
        "--tier1", action="store_true",
        help="按 Tier 1 门槛选角：gfl1 dialogue_turns>=100；"
             "gfl2 全部 g2-doll-* (forced_doll_profile) + dialogue_turns>=100",
    )
    p.add_argument(
        "--characters", default="",
        help="逗号分隔，如 gfl1:格琳娜,gfl2:闪电,gfl2:莱妮",
    )
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--timeout", type=int, default=900)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    t_start = time.monotonic()
    games = list(GAMES) if args.game == "all" else [args.game]
    if args.workers < 1:
        print("错误：--workers 必须 >= 1", file=sys.stderr)
        return 2

    # ---------- Stage A: zero-cost projection ----------
    t_a0 = time.monotonic()
    stage_a_report = {}
    indexes: dict[str, dict[str, dict]] = {}
    for game in games:
        chars_root = CHAR_DIR / game
        chars_root.mkdir(parents=True, exist_ok=True)
        projected, counts = stage_a_project(game, chars_root)
        idx = load_index(game)
        idx_map = {}
        for e in idx:
            if e.get("name_cn"):
                idx_map[e["name_cn"]] = e
            if e.get("dir_name"):
                idx_map.setdefault(e["dir_name"], e)
        indexes[game] = idx_map
        stage_a_report[game] = {
            "projected_characters": len(projected),
            "entries_by_character": counts,
        }
        print(
            f"[Stage A][{game}] 投影角色 {len(projected)} 人，"
            f"经历条目 {sum(counts.values())} 条（零 LLM 调用）"
        )
    stage_a_seconds = time.monotonic() - t_a0

    # ---------- Stage B targets ----------
    targets: list[tuple[str, str]] = []
    seen_targets = set()
    if args.characters.strip():
        for token in args.characters.split(","):
            token = token.strip()
            if not token:
                continue
            if ":" not in token:
                print(f"错误：--characters 格式应为 game:角色名，得到 {token}", file=sys.stderr)
                return 2
            g, n = token.split(":", 1)
            g, n = g.strip(), n.strip()
            if g not in GAMES:
                print(f"错误：未知作品 {g}", file=sys.stderr)
                return 2
            if g not in games:
                print(f"提示：角色 {g}:{n} 不在 --game 范围 {games} 内，已跳过")
                continue
            key = (g, n)
            if key not in seen_targets:
                seen_targets.add(key)
                targets.append(key)
    if args.tier1:
        for game in games:
            idx = load_index(game)
            for e in idx:
                if game == "gfl1":
                    ok = int(e.get("dialogue_turns", 0)) >= 100
                else:
                    ok = bool(e.get("forced_doll_profile")) or (
                        safe_str(e.get("dir_name")).startswith("g2-doll-")
                    ) or int(e.get("dialogue_turns", 0)) >= 100
                if ok:
                    name = safe_str(e.get("name_cn")) or safe_str(e.get("dir_name"))
                    key = (game, name)
                    if name and key not in seen_targets:
                        seen_targets.add(key)
                        targets.append(key)

    stats = Stats()
    client = LLMClient(args.model, args.timeout, stats)
    failed_records = []
    target_report = []
    skipped_resume = 0
    pending: list[dict] = []

    for game, name in targets:
        idx_map = indexes.get(game, {})
        entry = idx_map.get(name)
        actual_name = safe_str(entry.get("name_cn")) if entry else name
        dir_name = resolve_char_dir(game, name, idx_map)
        cdir = CHAR_DIR / game / dir_name
        bio_path = cdir / "biography.md"
        dossier_path = cdir / "arc_dossier.json"
        timeline_path = cdir / "timeline_raw.jsonl"

        if args.resume and bio_path.exists() and dossier_path.exists():
            ok = False
            try:
                if bio_path.stat().st_size > 50:
                    d = json.loads(dossier_path.read_text(encoding="utf-8"))
                    ok = isinstance(d, dict) and d.get("name_cn")
            except Exception:
                ok = False
            if ok:
                skipped_resume += 1
                target_report.append(
                    {"game": game, "character": actual_name, "status": "skipped_resume"}
                )
                print(f"[Stage B] --resume 跳过已完成角色 {game}:{actual_name}")
                continue

        entries = load_jsonl(timeline_path)
        if not entries:
            failed_records.append(
                {
                    "game": game,
                    "character": actual_name,
                    "error": "timeline_raw.jsonl 缺失或为空（当前已汇总章节中没有该角色动作记录）",
                }
            )
            continue
        pending.append(
            {
                "game": game,
                "name": actual_name,
                "cdir": cdir,
                "entries": entries,
            }
        )

    print(
        f"[Stage B] 目标角色 {len(targets)}，待处理 {len(pending)}，"
        f"resume 跳过 {skipped_resume}，workers={args.workers}"
    )

    failed_locks: dict[str, threading.Lock] = {g: threading.Lock() for g in games}
    failed_handles: dict[str, Any] = {}
    for game in games:
        fp = CHAR_DIR / game / "_char_build_failed.jsonl"
        if pending:
            fp.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if (args.resume and fp.exists()) else "w"
            failed_handles[game] = fp.open(mode, encoding="utf-8")
    try:
        def run_char(task):
            game = task["game"]
            name = task["name"]
            cdir = task["cdir"]
            entries = task["entries"]
            try:
                covered_scene_ids = {safe_str(e.get("scene_id")) for e in entries}
                covered_units = {safe_str(e.get("unit_id")) for e in entries}
                quotes = select_quotes(cdir, covered_scene_ids, covered_units)
                prompt = build_char_prompt(name, game, entries, quotes)
                text = client.call_text(prompt)
                bio, dossier = parse_char_output(text)
                dossier = normalize_dossier(dossier, name, game, entries)
                return {
                    "ok": True,
                    "game": game,
                    "name": name,
                    "cdir": cdir,
                    "bio": bio,
                    "dossier": dossier,
                }
            except Exception as e:  # noqa: BLE001
                return {
                    "ok": False,
                    "game": game,
                    "name": name,
                    "error": str(e),
                }

        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(run_char, t) for t in pending]
            for fut in as_completed(futs):
                res = fut.result()
                if res["ok"]:
                    cdir = res["cdir"]
                    bio_content = res["bio"].rstrip() + "\n"
                    dossier_content = (
                        json.dumps(res["dossier"], ensure_ascii=False, indent=2) + "\n"
                    )
                    # 新生成的传记/档案直接写出（resume 已跳过完成者）
                    (cdir / "biography.md").write_text(bio_content, encoding="utf-8")
                    (cdir / "arc_dossier.json").write_text(
                        dossier_content, encoding="utf-8"
                    )
                    with stats.lock:
                        stats.success_chars += 1
                    target_report.append(
                        {
                            "game": res["game"],
                            "character": res["name"],
                            "status": "success",
                            "biography": str(
                                (cdir / "biography.md").relative_to(WORKSPACE)
                            ),
                            "arc_dossier": str(
                                (cdir / "arc_dossier.json").relative_to(WORKSPACE)
                            ),
                        }
                    )
                    print(f"[Stage B] 完成角色 {res['game']}:{res['name']}")
                else:
                    with stats.lock:
                        stats.failed_chars += 1
                    rec = {
                        "game": res["game"],
                        "character": res["name"],
                        "error": res["error"],
                        "failed_at": now_iso(),
                    }
                    failed_records.append(rec)
                    print(
                        f"[Stage B] 失败角色 {res['game']}:{res['name']}: "
                        f"{res['error'][:200]}",
                        file=sys.stderr,
                    )
    finally:
        for h in failed_handles.values():
            h.close()

    # 写入失败队列（非 resume 覆盖，resume 追加）
    for game in games:
        recs = [r for r in failed_records if r["game"] == game]
        fp = CHAR_DIR / game / "_char_build_failed.jsonl"
        if recs:
            fp.parent.mkdir(parents=True, exist_ok=True)
            with fp.open("a" if args.resume else "w", encoding="utf-8") as h:
                for r in recs:
                    h.write(json.dumps(r, ensure_ascii=False) + "\n")
        elif not pending and not args.resume:
            # 无失败且非 resume 时确保失败队列为空文件
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("", encoding="utf-8")

    elapsed = time.monotonic() - t_start
    stage_b_seconds = elapsed - stage_a_seconds
    avg_call = stats.call_seconds / stats.calls if stats.calls else 0.0
    report = {
        "script": "build_char_timelines.py",
        "timestamp": now_iso(),
        "args": vars(args),
        "wall_seconds": round(elapsed, 2),
        "stage_a_seconds": round(stage_a_seconds, 2),
        "stage_b_seconds": round(stage_b_seconds, 2),
        "opencode_calls": stats.calls,
        "opencode_call_failures": stats.call_failures,
        "opencode_call_seconds_total": round(stats.call_seconds, 2),
        "opencode_call_seconds_avg": round(avg_call, 2),
        "opencode_call_seconds_min": round(stats.min_call_seconds or 0.0, 2),
        "opencode_call_seconds_max": round(stats.max_call_seconds, 2),
        "target_characters": len(targets),
        "success_characters_this_run": stats.success_chars,
        "failed_characters_this_run": stats.failed_chars,
        "skipped_resume": skipped_resume,
        "stage_a": stage_a_report,
        "stage_b_targets": target_report,
        "failed_records": failed_records,
    }
    p = CHAR_DIR / "layer2b_stats.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("STATS_JSON " + json.dumps(report, ensure_ascii=False))
    return 0 if report["failed_characters_this_run"] == 0 and not failed_records else 1


if __name__ == "__main__":
    sys.exit(main())
