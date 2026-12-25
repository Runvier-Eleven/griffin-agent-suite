#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Layer 2A (Reduce by Unit): 将小节摘要聚合为单元总纲与编年总览。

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

GAMES = ("gfl1", "gfl2")
DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash"
DEFAULT_SKIP_UNITS = ["g2-other-battle"]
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
        self.success_units = 0
        self.failed_units = 0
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

    def call_json(self, prompt: str) -> Any:
        last_err: Exception | None = None
        for attempt in range(RETRY_MAX + 1):
            try:
                out = self.call_once(prompt)
                return extract_json(out)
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


UNIT_PROMPT_HEADER = """你是《少女前线》/《少女前线2：追放》的严谨剧情总纲编辑。
请基于下面给出的同一剧情单元内各小节的摘要，撰写该单元的总纲。
硬性要求：
1. 严格只依据所给小节摘要，禁止脑补、禁止引入本单元以外的后续剧情或同人设定。
2. overview 用中文写 400-800 字的起承转合总纲，按事件发展顺序概括起因、发展、转折、收束/悬念。
3. turning_points 列出 2-6 个关键转折点（字符串数组）。
4. cliffhangers 列出本单元结尾的悬念/伏笔（字符串数组；没有则 []）。
5. main_cast_arcs 为对象：键为主要角色名，值为该角色在本单元内的经历与变化弧光（字符串）。
6. 只输出一个合法 JSON 对象，不要 Markdown 代码围栏或解释文字：
{
  "overview": "...",
  "turning_points": ["..."],
  "cliffhangers": ["..."],
  "main_cast_arcs": {"角色名": "..."}
}

待汇总单元信息与各小节摘要：
"""


def build_unit_prompt(meta: dict, sections: list[dict]) -> str:
    lines = [
        f"unit_id: {meta['unit_id']}",
        f"game: {meta['game']}",
        f"category: {meta['category']}",
        f"unit_title: {meta['unit_title']}",
        f"timeline_order: {meta['timeline_order']}",
        f"section_count: {len(sections)}",
        "",
        "各小节摘要：",
    ]
    for s in sorted(sections, key=lambda x: int(x.get("section_index", 0))):
        lines.append(
            f"\n### [{s.get('section_index')}] {s.get('section_title', '')} "
            f"(scene_id={s.get('scene_id')})"
        )
        lines.append(f"摘要: {s.get('summary', '')}")
        ke = s.get("key_events") or []
        if ke:
            lines.append("关键事件: " + "；".join(str(x) for x in ke))
        ca = s.get("character_actions") or {}
        if ca:
            lines.append(
                "角色行为: "
                + "；".join(f"{k}: {v}" for k, v in ca.items())
            )
        rel = s.get("relations") or []
        if rel:
            rel_txt = []
            for r in rel:
                if isinstance(r, dict):
                    pair = r.get("pair") or []
                    rel_txt.append(f"{'/'.join(map(str, pair))}: {r.get('note', '')}")
            if rel_txt:
                lines.append("关系: " + "；".join(rel_txt))
    return UNIT_PROMPT_HEADER + "\n".join(lines)


def normalize_unit_fields(obj: Any) -> dict:
    if isinstance(obj, list):
        obj = obj[0] if obj else {}
    if not isinstance(obj, dict):
        raise ValueError("单元总纲返回不是 JSON 对象")
    overview = safe_str(obj.get("overview"))
    if not overview:
        raise ValueError("缺少 overview")

    def to_str_list(v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [v.strip()] if v.strip() else []
        if isinstance(v, list):
            out = []
            for x in v:
                if isinstance(x, str):
                    if x.strip():
                        out.append(x.strip())
                elif isinstance(x, dict) and x:
                    out.append(json.dumps(x, ensure_ascii=False))
                elif x is not None:
                    out.append(str(x))
            return out
        return [str(v)]

    turning_points = to_str_list(obj.get("turning_points"))
    cliffhangers = to_str_list(obj.get("cliffhangers"))
    arcs_raw = obj.get("main_cast_arcs") or {}
    main_cast_arcs: dict[str, str] = {}
    if isinstance(arcs_raw, dict):
        for k, v in arcs_raw.items():
            kk, vv = safe_str(k), safe_str(v)
            if kk and vv:
                main_cast_arcs[kk] = vv
    elif isinstance(arcs_raw, list):
        for item in arcs_raw:
            if isinstance(item, dict):
                name = safe_str(item.get("name") or item.get("character") or item.get("角色"))
                arc = safe_str(item.get("arc") or item.get("summary") or item.get("成长弧光"))
                if name and arc:
                    main_cast_arcs[name] = arc
    return {
        "overview": overview,
        "turning_points": turning_points,
        "cliffhangers": cliffhangers,
        "main_cast_arcs": main_cast_arcs,
    }


def build_master_md(game: str, units: list[dict]) -> str:
    units = sorted(units, key=lambda u: (int(u.get("timeline_order", 0)), u.get("unit_id", "")))
    game_title = "少女前线 (GFL1)" if game == "gfl1" else "少女前线2：追放 (GFL2)"
    lines = [
        f"# {game_title} 编年总览（Master Timeline）",
        "",
        f"> 由 `scripts/build_story_timeline.py` 基于 `section_summaries.jsonl` 自动生成；"
        f"共 {len(units)} 个已汇总单元，按 `timeline_order` 升序排列。",
        "",
        "## 章节索引",
        "",
        "| timeline_order | unit_id | 分类 | 标题 | 小节数 | 原文 |",
        "|---:|---|---|---|---:|---|",
    ]
    for u in units:
        title = str(u.get("unit_title", "")).replace("|", "\\|")
        uid = u.get("unit_id", "")
        raw_rel = f"02_全剧情电子书合集_EPUB_PDF_TXT/{game}/{uid}/{uid}.cn.txt"
        raw_link = f"[原文](file://{WORKSPACE}/{raw_rel})" if (WORKSPACE / raw_rel).exists() else ""
        lines.append(
            f"| {u.get('timeline_order', '')} | `{uid}` | "
            f"{u.get('category', '')} | {title} | {u.get('section_count', 0)} | {raw_link} |"
        )
    lines.append("")
    lines.append("## 单元总纲")
    lines.append("")
    for u in units:
        uid = u.get("unit_id", "")
        raw_rel = f"02_全剧情电子书合集_EPUB_PDF_TXT/{game}/{uid}/{uid}.cn.txt"
        raw_suffix = f" · [查看原文](file://{WORKSPACE}/{raw_rel})" if (WORKSPACE / raw_rel).exists() else ""
        lines.append(
            f"### [{u.get('timeline_order', '')}] {u.get('unit_title', '')} "
            f"(`{uid}` · {u.get('category', '')} · "
            f"{u.get('section_count', 0)} 小节){raw_suffix}"
        )
        lines.append("")
        lines.append(str(u.get("overview", "")).strip())
        lines.append("")
        tp = u.get("turning_points") or []
        if tp:
            lines.append("**关键转折点：**")
            for x in tp:
                lines.append(f"- {x}")
            lines.append("")
        cl = u.get("cliffhangers") or []
        if cl:
            lines.append("**结尾悬念/伏笔：**")
            for x in cl:
                lines.append(f"- {x}")
            lines.append("")
        arcs = u.get("main_cast_arcs") or {}
        if isinstance(arcs, dict) and arcs:
            lines.append("**主要角色弧光：**")
            for name, arc in arcs.items():
                lines.append(f"- **{name}**：{arc}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Layer 2A: 单元总纲与编年总览")
    p.add_argument("--game", choices=["gfl1", "gfl2", "all"], default="all")
    p.add_argument("--units", default="", help="逗号分隔 unit_id")
    p.add_argument("--all", action="store_true")
    p.add_argument(
        "--skip-units",
        default=",".join(DEFAULT_SKIP_UNITS),
        help="逗号分隔跳过单元，默认 g2-other-battle；传空字符串不跳过",
    )
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--timeout", type=int, default=900)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    t_start = time.monotonic()
    games = list(GAMES) if args.game == "all" else [args.game]
    units = [u.strip() for u in args.units.split(",") if u.strip()]
    skip_units = {u.strip() for u in args.skip_units.split(",") if u.strip()}
    if not args.all and not units:
        print("错误：请指定 --units 或 --all", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("错误：--workers 必须 >= 1", file=sys.stderr)
        return 2

    stats = Stats()
    client = LLMClient(args.model, args.timeout, stats)
    game_reports = []

    for game in games:
        sec_path = SUM_DIR / game / "section_summaries.jsonl"
        manifest_path = IR_DIR / game / "manifest.json"
        if not manifest_path.exists():
            print(f"错误：缺少 {manifest_path}", file=sys.stderr)
            return 2
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(manifest, dict):
            manifest = manifest.get("units", [])
        manifest_map = {
            m["unit_id"]: m for m in manifest if isinstance(m, dict) and "unit_id" in m
        }
        sections = load_jsonl(sec_path)
        if not sections:
            print(f"[{game}] 无 section_summaries，跳过。")
            continue
        by_unit: dict[str, list[dict]] = {}
        for s in sections:
            if s.get("unit_id"):
                by_unit.setdefault(s["unit_id"], []).append(s)

        available = set(by_unit)
        if args.all:
            selected = available
        else:
            wanted = [u for u in units if u in available]
            for u in units:
                if u not in available:
                    # 单元可能属于另一个游戏，--game all 时忽略
                    print(f"[{game}] 提示：无单元 {u} 的小节摘要")
            selected = set(wanted)
        selected = {u for u in selected if u not in skip_units}
        if not selected:
            print(f"[{game}] 无匹配单元，跳过。")
            continue

        out_dir = SUM_DIR / game
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "unit_summaries.jsonl"
        failed_path = out_dir / "unit_summaries_failed.jsonl"

        existing_ids = set()
        if args.resume and out_path.exists():
            for rec in load_jsonl(out_path):
                if rec.get("unit_id"):
                    existing_ids.add(rec["unit_id"])
        else:
            out_path.write_text("", encoding="utf-8")
            failed_path.write_text("", encoding="utf-8")

        pending_units = sorted(
            [u for u in selected if u not in existing_ids],
            key=lambda u: (int(manifest_map.get(u, {}).get("timeline_order", 0)), u),
        )
        skipped = len(selected) - len(pending_units)
        if skipped:
            print(f"[{game}] --resume 跳过已完成单元 {skipped} 个")
        print(
            f"[{game}] 目标单元 {len(selected)}，待处理 {len(pending_units)}"
            f"（workers={args.workers}）"
        )

        tasks = []
        for uid in pending_units:
            m = manifest_map.get(uid, {})
            us = sorted(by_unit[uid], key=lambda x: int(x.get("section_index", 0)))
            first = us[0]
            meta = {
                "unit_id": uid,
                "game": game,
                "category": safe_str(m.get("category")) or safe_str(first.get("category")) or "unknown",
                "unit_title": safe_str(m.get("title_cn"))
                or safe_str(first.get("unit_title"))
                or uid,
                "timeline_order": int(
                    m.get("timeline_order", first.get("timeline_order", 0))
                ),
                "section_count": len(us),
            }
            tasks.append((meta, us))

        write_lock = threading.Lock()
        failed_lock = threading.Lock()
        out_handle = out_path.open("a", encoding="utf-8") if tasks else None
        failed_handle = failed_path.open("a", encoding="utf-8") if tasks else None
        try:
            def run_task(task):
                meta, us = task
                try:
                    prompt = build_unit_prompt(meta, us)
                    obj = client.call_json(prompt)
                    fields = normalize_unit_fields(obj)
                    rec = {
                        "unit_id": meta["unit_id"],
                        "game": meta["game"],
                        "category": meta["category"],
                        "unit_title": meta["unit_title"],
                        "timeline_order": meta["timeline_order"],
                        "section_count": meta["section_count"],
                        "overview": fields["overview"],
                        "turning_points": fields["turning_points"],
                        "cliffhangers": fields["cliffhangers"],
                        "main_cast_arcs": fields["main_cast_arcs"],
                    }
                    return {"ok": True, "record": rec}
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "meta": meta, "error": str(e)}

            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = [ex.submit(run_task, t) for t in tasks]
                for fut in as_completed(futs):
                    res = fut.result()
                    if res["ok"]:
                        append_jsonl(out_handle, write_lock, res["record"])
                        with stats.lock:
                            stats.success_units += 1
                        print(f"[{game}] 完成单元 {res['record']['unit_id']} ({res['record']['section_count']} 小节)")
                    else:
                        m = res["meta"]
                        with stats.lock:
                            stats.failed_units += 1
                        fail_rec = {
                            "unit_id": m["unit_id"],
                            "game": game,
                            "unit_title": m["unit_title"],
                            "error": res["error"],
                            "failed_at": now_iso(),
                        }
                        append_jsonl(failed_handle, failed_lock, fail_rec)
                        print(
                            f"[{game}] 失败单元 {m['unit_id']}: {res['error'][:200]}",
                            file=sys.stderr,
                        )
        finally:
            if out_handle:
                out_handle.close()
            if failed_handle:
                failed_handle.close()

        all_units = load_jsonl(out_path)
        # 若 resume 且文件已存在重复 unit_id，保留最后一条
        dedup = {}
        for rec in all_units:
            if rec.get("unit_id"):
                dedup[rec["unit_id"]] = rec
        all_units = list(dedup.values())
        master_content = build_master_md(game, all_units)
        master_path = out_dir / "master_timeline.md"
        changed = write_if_changed(master_path, master_content)
        covered = sorted(
            [r["unit_id"] for r in all_units if r.get("unit_id") in selected]
        )
        game_reports.append(
            {
                "game": game,
                "target_units": len(selected),
                "completed_units_in_file": len(covered),
                "completed_unit_ids": covered,
                "skipped_resume": skipped,
                "master_timeline": str(master_path.relative_to(WORKSPACE)),
                "master_timeline_changed": changed,
            }
        )
        print(
            f"[{game}] 单元总纲文件现有 {len(all_units)} 条；"
            f"master_timeline.md {'已更新' if changed else '无变化'}"
        )

    elapsed = time.monotonic() - t_start
    avg_call = stats.call_seconds / stats.calls if stats.calls else 0.0
    report = {
        "script": "build_story_timeline.py",
        "timestamp": now_iso(),
        "args": vars(args),
        "wall_seconds": round(elapsed, 2),
        "opencode_calls": stats.calls,
        "opencode_call_failures": stats.call_failures,
        "opencode_call_seconds_total": round(stats.call_seconds, 2),
        "opencode_call_seconds_avg": round(avg_call, 2),
        "opencode_call_seconds_min": round(stats.min_call_seconds or 0.0, 2),
        "opencode_call_seconds_max": round(stats.max_call_seconds, 2),
        "success_units_this_run": stats.success_units,
        "failed_units_this_run": stats.failed_units,
        "games": game_reports,
    }
    if args.game == "all":
        p = SUM_DIR / "layer2a_stats_all.json"
    else:
        p = SUM_DIR / args.game / "layer2a_stats.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("STATS_JSON " + json.dumps(report, ensure_ascii=False))
    return 0 if report["failed_units_this_run"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
