#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Layer 1 (Map): 逐小节（支持同单元相邻小节打包）生成结构化事件摘要。

所有 LLM 调用均经过本机 `opencode run --auto --archived --format default`
并通过 stdin 传入 prompt，避免命令行长度限制与 shell 引号注入。
仅依赖 Python 3 标准库。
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
MAX_SECTION_CHARS = 9000
RETRY_MAX = 2
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s or "")


def extract_json(text: str) -> Any:
    """从可能带代码围栏/前后说明的文本中抽取第一个可解析 JSON。"""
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
        self.success_sections = 0
        self.failed_sections = 0
        self.batches = 0
        self.split_sections = 0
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
                raise RuntimeError(
                    f"opencode 空输出: {strip_ansi(proc.stderr)[:500]}"
                )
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
    line = json.dumps(obj, ensure_ascii=False)
    with lock:
        handle.write(line + "\n")
        handle.flush()


def safe_str(v: Any, default: str = "") -> str:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip()
    return str(v).strip()


def section_turns(scene: dict) -> list[dict]:
    turns = []
    for t in scene.get("turns", []):
        if t.get("is_system_tip") or t.get("is_missing_translation"):
            continue
        text = safe_str(t.get("text_raw")) or safe_str(t.get("text_norm"))
        if not text:
            continue
        speaker = (
            safe_str(t.get("speaker_resolved"))
            or safe_str(t.get("speaker_norm"))
            or safe_str(t.get("speaker_raw"))
        )
        turns.append({"speaker": speaker, "text": text})
    return turns


def turns_to_text(turns: list[dict]) -> str:
    lines = []
    for t in turns:
        if t["speaker"]:
            lines.append(f"[{t['speaker']}] {t['text']}")
        else:
            lines.append(t["text"])
    return "\n".join(lines)


def section_chars(scene: dict) -> int:
    return sum(len(t["text"]) + len(t["speaker"]) + 3 for t in section_turns(scene))


def metadata_for(scene: dict, game: str, manifest_map: dict) -> dict:
    unit_id = scene["unit_id"]
    m = manifest_map.get(unit_id, {})
    return {
        "scene_id": scene["scene_id"],
        "game": game,
        "unit_id": unit_id,
        "unit_title": safe_str(scene.get("unit_title_raw"))
        or safe_str(m.get("title_cn"))
        or unit_id,
        "section_index": int(scene["section_index"]),
        "section_title": safe_str(scene.get("section_title_raw"))
        or f"第{int(scene['section_index']) + 1}节",
        "timeline_order": int(scene["timeline_order"]),
    }


def normalize_llm_fields(item: dict) -> dict:
    summary = safe_str(item.get("summary"))
    if not summary:
        raise ValueError("缺少 summary")
    key_events_raw = item.get("key_events") or []
    if isinstance(key_events_raw, str):
        key_events_raw = [key_events_raw]
    key_events = [safe_str(x) for x in key_events_raw if safe_str(x)]
    location = safe_str(item.get("location"))
    if not location:
        location = "未明确"
    time_hint = item.get("time_hint")
    if isinstance(time_hint, str):
        time_hint = time_hint.strip() or None
    elif time_hint is not None and not isinstance(time_hint, str):
        time_hint = str(time_hint)
    ca_raw = item.get("character_actions") or {}
    character_actions: dict[str, str] = {}
    if isinstance(ca_raw, dict):
        for k, v in ca_raw.items():
            kk, vv = safe_str(k), safe_str(v)
            if kk and vv:
                character_actions[kk] = vv
    rel_raw = item.get("relations") or []
    relations = []
    if isinstance(rel_raw, list):
        for r in rel_raw:
            if not isinstance(r, dict):
                continue
            pair = r.get("pair")
            note = safe_str(r.get("note"))
            if isinstance(pair, list) and len(pair) == 2:
                a, b = safe_str(pair[0]), safe_str(pair[1])
                if a and b and note:
                    relations.append({"pair": [a, b], "note": note})
    return {
        "summary": summary,
        "key_events": key_events,
        "location": location,
        "time_hint": time_hint,
        "character_actions": character_actions,
        "relations": relations,
    }


def make_record(meta: dict, fields: dict) -> dict:
    return {
        "scene_id": meta["scene_id"],
        "game": meta["game"],
        "unit_id": meta["unit_id"],
        "unit_title": meta["unit_title"],
        "section_index": meta["section_index"],
        "section_title": meta["section_title"],
        "timeline_order": meta["timeline_order"],
        "summary": fields["summary"],
        "key_events": fields["key_events"],
        "location": fields["location"],
        "time_hint": fields["time_hint"],
        "character_actions": fields["character_actions"],
        "relations": fields["relations"],
    }


SCHEMA_HINT = """{
  "summary": "100-250字客观事件梗概，按本小节实际内容叙述，不编造、不引入后续剧透",
  "key_events": ["本小节发生的具体事件1", "具体事件2"],
  "location": "事件发生地点（若文本未明确写'未明确'）",
  "time_hint": "文本中明确的时间线索字符串，否则 null",
  "character_actions": {
    "角色名": "该角色在本小节中的具体行为、决定、遭遇或情绪变化"
  },
  "relations": [
    {"pair": ["角色A", "角色B"], "note": "两人在本小节中的互动或关系变化简述"}
  ]
}"""


BATCH_PROMPT_HEADER = """你是《少女前线》/《少女前线2：追放》的严谨剧情档案整理员。
请阅读下面给定的小节元文本，为每个小节各自输出结构化摘要。

硬性要求：
1. 严格忠实于所给文本，只总结本小节实际出现的内容；禁止脑补、禁止引入未给出的后续剧情、禁止同人设定。
2. summary 用中文写 100-250 字的客观事件梗概；key_events 列出 2-5 个本小节关键事件。
3. character_actions 只列出在本小节实际出场/被提及且有动作或情绪表现的角色，键名使用文本中的人物称呼；动作描述要具体。
4. relations 仅记录本小节实际体现的人物关系互动或变化，pair 必须含两个角色名；没有则输出 []。
5. location 写本小节主要地点；time_hint 只在文本明确给出时间线索时填写，否则 null。
6. 只输出一个合法 JSON 对象，不要输出 Markdown 代码围栏或任何解释文字。
7. 输出格式：
{"sections": [
  {"scene_id": "给定scene_id", ...按下方单节字段结构...}
]}
每个小节对象必须包含以下字段（scene_id 原样回填）：
""" + SCHEMA_HINT + """

待总结小节：
"""

SINGLE_PROMPT_HEADER = """你是《少女前线》/《少女前线2：追放》的严谨剧情档案整理员。
请阅读下面给定的小节元文本（可能是不完整分段的一部分），输出该小节的 JSON 结构化摘要。

硬性要求：
1. 严格忠实于所给文本，只总结实际出现的内容；禁止脑补、禁止引入后续剧情或同人设定。
2. summary 用中文写 100-250 字客观事件梗概（若为分段则概括本段实际内容）。
3. character_actions 只列出实际出场的角色；relations 仅记录实际体现的关系；无则 []。
4. 只输出一个合法 JSON 对象，不要 Markdown 围栏或解释文字。字段结构：
""" + SCHEMA_HINT + """

待总结小节：
"""

MERGE_PROMPT_HEADER = """你是一名严谨的剧情档案编辑。下面同一小节被分成若干段分别总结了。
请把它们合并成该小节唯一的最终结构化摘要，不要引入给定分段中没有的信息，不要剧透。
只输出一个合法 JSON 对象，不要 Markdown 围栏或解释文字。字段结构：
""" + SCHEMA_HINT + """

小节标题与分段摘要如下：
"""


def make_section_block(meta: dict, turns: list[dict]) -> str:
    return (
        f"\n<<<SECTION scene_id={meta['scene_id']} "
        f"unit={meta['unit_id']} index={meta['section_index']} "
        f"title={meta['section_title']}>>>\n"
        f"{turns_to_text(turns)}\n<<<END SECTION>>>\n"
    )


def summarize_batch(client: LLMClient, items: list[tuple[dict, list[dict]]]) -> dict[str, dict]:
    prompt = BATCH_PROMPT_HEADER
    for meta, turns in items:
        prompt += make_section_block(meta, turns)
    prompt += (
        "\n请严格按顺序返回 {\"sections\": [...]}，每个元素带 scene_id；"
        f"本节包含 {len(items)} 个小节。"
    )
    obj = client.call_json(prompt)
    if isinstance(obj, dict):
        sections = obj.get("sections") or obj.get("summaries") or obj.get("results")
        if sections is None and len(items) == 1 and ("summary" in obj or "key_events" in obj):
            sections = [obj]
    elif isinstance(obj, list):
        sections = obj
    else:
        sections = None
    if not isinstance(sections, list) or len(sections) != len(items):
        raise ValueError(
            f"批量返回小节数不匹配: 期望 {len(items)}，得到 "
            f"{len(sections) if isinstance(sections, list) else type(sections)}"
        )
    result: dict[str, dict] = {}
    id_map = {m["scene_id"]: m for m, _ in items}
    for idx, sec in enumerate(sections):
        if not isinstance(sec, dict):
            raise ValueError("批量返回元素不是对象")
        sid = safe_str(sec.get("scene_id"))
        meta = id_map.get(sid) or items[idx][0]
        if meta["scene_id"] in result:
            # 若模型重复 scene_id，则按顺序回落到当前 idx
            meta = items[idx][0]
        fields = normalize_llm_fields(sec)
        result[meta["scene_id"]] = make_record(meta, fields)
    if len(result) != len(items):
        raise ValueError("批量返回 scene_id 去重后数量不足")
    return result


def split_turns(turns: list[dict], max_chars: int = 6000) -> list[list[dict]]:
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    cur_len = 0
    for t in turns:
        l = len(t["text"]) + len(t["speaker"]) + 3
        if cur and cur_len + l > max_chars:
            chunks.append(cur)
            cur, cur_len = [], 0
        # 单条超长 turn 也允许单独成段
        cur.append(t)
        cur_len += l
    if cur:
        chunks.append(cur)
    return chunks or [[]]


def summarize_long_section(client: LLMClient, meta: dict, turns: list[dict]) -> dict:
    chunks = split_turns(turns)
    partials = []
    for i, ch_turns in enumerate(chunks):
        prompt = (
            SINGLE_PROMPT_HEADER
            + f"\n[分段 {i + 1}/{len(chunks)}] "
            + make_section_block(meta, ch_turns)
        )
        obj = client.call_json(prompt)
        if isinstance(obj, list):
            obj = obj[0] if obj else {}
        if not isinstance(obj, dict):
            raise ValueError("单节返回不是 JSON 对象")
        partials.append(normalize_llm_fields(obj))
    if len(partials) == 1:
        return make_record(meta, partials[0])
    merge_prompt = (
        MERGE_PROMPT_HEADER
        + f"scene_id={meta['scene_id']} title={meta['section_title']}\n"
        + json.dumps(partials, ensure_ascii=False, indent=2)
    )
    merged = client.call_json(merge_prompt)
    if isinstance(merged, list):
        merged = merged[0] if merged else {}
    if not isinstance(merged, dict):
        raise ValueError("归并返回不是 JSON 对象")
    return make_record(meta, normalize_llm_fields(merged))


def build_work_items(
    pending: list[dict], manifest_map: dict, batch_chars: int
) -> list[tuple[str, dict, list[Any]]]:
    """把待处理小节转为工作项：('batch', meta, [(meta,turns)...]) 或 ('long', scene, meta)。"""
    items: list[tuple[str, dict, list[Any]]] = []
    cur_batch: list[tuple[dict, list[dict]]] = []
    cur_chars = 0
    cur_unit = None

    def flush():
        nonlocal cur_batch, cur_chars, cur_unit
        if cur_batch:
            # 单小节批次也走 batch 调用（统一使用 BATCH prompt）
            items.append(("batch", cur_batch[0][0], cur_batch))
            cur_batch = []
            cur_chars = 0
            cur_unit = None

    for scene in sorted(pending, key=lambda s: (s["unit_id"], int(s["section_index"]))):
        meta = metadata_for(scene, scene["game"], manifest_map)
        turns = section_turns(scene)
        chars = sum(len(t["text"]) + len(t["speaker"]) + 3 for t in turns)
        if chars > MAX_SECTION_CHARS:
            flush()
            items.append(("long", meta, scene))
            continue
        if (
            cur_batch
            and (meta["unit_id"] != cur_unit or cur_chars + chars > batch_chars)
        ):
            flush()
        cur_batch.append((meta, turns))
        cur_chars += chars
        cur_unit = meta["unit_id"]
    flush()
    return items


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Layer 1: 小节结构化摘要")
    p.add_argument("--game", choices=["gfl1", "gfl2", "all"], default="all")
    p.add_argument("--units", default="", help="逗号分隔 unit_id，如 g1-ep-1")
    p.add_argument("--all", action="store_true", help="处理全部单元")
    p.add_argument(
        "--skip-units",
        default=",".join(DEFAULT_SKIP_UNITS),
        help="逗号分隔跳过单元，默认 g2-other-battle；传空字符串不跳过",
    )
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--batch-chars", type=int, default=4500)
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
    total_wall = 0.0
    game_reports = []

    for game in games:
        scenes_path = IR_DIR / game / "scenes_cn.jsonl"
        manifest_path = IR_DIR / game / "manifest.json"
        if not scenes_path.exists():
            print(f"错误：缺少 {scenes_path}", file=sys.stderr)
            return 2
        scenes = load_jsonl(scenes_path)
        manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.exists()
            else []
        )
        if isinstance(manifest, dict):
            manifest = manifest.get("units", [])
        manifest_map = {m["unit_id"]: m for m in manifest if isinstance(m, dict) and "unit_id" in m}

        available = {s["unit_id"] for s in scenes}
        if args.all:
            selected = available
        else:
            missing = [u for u in units if u not in available]
            if missing:
                print(
                    f"错误：{game} 中未找到单元 {missing}", file=sys.stderr
                )
                # 该游戏没有指定单元时不算致命（--game all + 指定单元可能只属于一个游戏）
                selected = set(units) & available
            else:
                selected = set(units)
        selected = {u for u in selected if u not in skip_units}
        target_scenes = [s for s in scenes if s["unit_id"] in selected]
        if not target_scenes:
            print(f"[{game}] 无匹配小节，跳过。")
            continue

        out_dir = SUM_DIR / game
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "section_summaries.jsonl"
        failed_path = out_dir / "section_summaries_failed.jsonl"

        existing_ids = set()
        if args.resume and out_path.exists():
            for rec in load_jsonl(out_path):
                if rec.get("scene_id"):
                    existing_ids.add(rec["scene_id"])
        else:
            # 非 resume 重新生成：清空本游戏输出，避免旧行重复
            out_path.write_text("", encoding="utf-8")
            failed_path.write_text("", encoding="utf-8")

        pending = [s for s in target_scenes if s["scene_id"] not in existing_ids]
        target_count = len(target_scenes)
        skipped = target_count - len(pending)
        if skipped:
            print(f"[{game}] --resume 跳过已完成小节 {skipped} 条")

        work_items = build_work_items(pending, manifest_map, args.batch_chars)
        print(
            f"[{game}] 目标小节 {target_count}，待处理 {len(pending)}，"
            f"打包工作项 {len(work_items)}（workers={args.workers}, "
            f"batch_chars={args.batch_chars}）"
        )

        write_lock = threading.Lock()
        failed_lock = threading.Lock()
        # 仅在确实有输出可写时打开文件；resume 全完成时保持文件不动
        out_handle = out_path.open("a", encoding="utf-8") if pending else None
        failed_handle = failed_path.open("a", encoding="utf-8") if pending else None
        try:
            def run_item(item):
                kind, meta, payload = item
                try:
                    if kind == "long":
                        stats.split_sections += 1
                        rec = summarize_long_section(client, meta, section_turns(payload))
                        return [rec]
                    else:
                        records = summarize_batch(client, payload)
                        return [records[m["scene_id"]] for m, _ in payload]
                except Exception as e:  # noqa: BLE001
                    return {"__error__": str(e), "kind": kind, "meta": meta, "payload": payload}

            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = [ex.submit(run_item, it) for it in work_items]
                for fut in as_completed(futs):
                    res = fut.result()
                    if isinstance(res, dict) and "__error__" in res:
                        err = res
                        with stats.lock:
                            stats.failed_sections += (
                                len(err["payload"]) if err["kind"] == "batch" else 1
                            )
                            stats.batches += 1 if err["kind"] == "batch" else 0
                        meta = err["meta"]
                        fail_rec = {
                            "scene_id": meta["scene_id"],
                            "game": game,
                            "unit_id": meta["unit_id"],
                            "unit_title": meta["unit_title"],
                            "section_index": meta["section_index"],
                            "section_title": meta["section_title"],
                            "error": err["__error__"],
                            "failed_at": now_iso(),
                        }
                        if err["kind"] == "batch":
                            fail_rec["scene_ids"] = [m["scene_id"] for m, _ in err["payload"]]
                        append_jsonl(failed_handle, failed_lock, fail_rec)
                        print(
                            f"[{game}] 失败 {meta['scene_id']}: {err['__error__'][:200]}",
                            file=sys.stderr,
                        )
                    else:
                        for rec in res:
                            append_jsonl(out_handle, write_lock, rec)
                            with stats.lock:
                                stats.success_sections += 1
                        with stats.lock:
                            stats.batches += 1 if len(res) >= 1 else 0
                        print(f"[{game}] 完成 {len(res)} 小节: " + ", ".join(r["scene_id"] for r in res))
        finally:
            if out_handle:
                out_handle.close()
            if failed_handle:
                failed_handle.close()

        # 统计该游戏现有完成条数（含之前 resume 已存在）
        done_all = load_jsonl(out_path)
        done_ids = {r["scene_id"] for r in done_all if r.get("scene_id")}
        covered_units = sorted({r["unit_id"] for r in done_all if r.get("unit_id")})
        game_reports.append(
            {
                "game": game,
                "target_sections": target_count,
                "completed_in_file": len(done_ids),
                "completed_units": covered_units,
                "skipped_resume": skipped,
                "unfinished": target_count - len(done_ids & {s["scene_id"] for s in target_scenes}),
            }
        )
        print(
            f"[{game}] 输出完成 {len(done_ids)}/{target_count} 小节；"
            f"单元: {', '.join(covered_units)}"
        )

    elapsed = time.monotonic() - t_start
    avg_call = stats.call_seconds / stats.calls if stats.calls else 0.0
    report = {
        "script": "summarize_sections.py",
        "timestamp": now_iso(),
        "args": vars(args),
        "wall_seconds": round(elapsed, 2),
        "opencode_calls": stats.calls,
        "opencode_call_failures": stats.call_failures,
        "opencode_call_seconds_total": round(stats.call_seconds, 2),
        "opencode_call_seconds_avg": round(avg_call, 2),
        "opencode_call_seconds_min": round(stats.min_call_seconds or 0.0, 2),
        "opencode_call_seconds_max": round(stats.max_call_seconds, 2),
        "success_sections_this_run": stats.success_sections,
        "failed_sections_this_run": stats.failed_sections,
        "batches_this_run": stats.batches,
        "split_sections_this_run": stats.split_sections,
        "games": game_reports,
    }
    # 写侧车统计（按 game 分文件，all 时另写一份汇总）
    stats_paths = []
    if args.game == "all":
        p = SUM_DIR / "layer1_stats_all.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stats_paths.append(str(p))
    else:
        p = SUM_DIR / args.game / "layer1_stats.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stats_paths.append(str(p))
    print("STATS_JSON " + json.dumps(report, ensure_ascii=False))
    return 0 if report["failed_sections_this_run"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
