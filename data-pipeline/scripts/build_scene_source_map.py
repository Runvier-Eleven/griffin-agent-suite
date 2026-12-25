#!/usr/bin/env python3
"""为 GFL1 / GFL2 每个 scene_id 构建指向原始 .cn.txt 的精确起止行号映射，并回填到已有小节摘要。

仅以只读方式扫描 02_全剧情电子书合集_EPUB_PDF_TXT/，绝对不修改任何原始 TXT 文件。
纯 Python 3 标准库实现。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(os.environ.get("GFL_WORK_DIR") or Path(__file__).resolve().parents[1])
IR_DIR = ROOT / "data" / "ir"
SUM_DIR = ROOT / "data" / "summaries"
SEP_LINE = "=" * 60


def scan_raw_sections(raw_path: Path) -> List[Tuple[str, int, int]]:
    """扫描单个原始 .cn.txt，返回 [(section_title, start_line_1based, end_line_1based), ...]。

    start_line 为顶部分隔线 `===` 所在行号（1-based）；
    end_line 为下一小节顶部分隔线前（或文件末尾）最后一个非空行行号（1-based）。
    """
    text = raw_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    headers: List[Tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip() == SEP_LINE:
            # 兼容 1~4 行标题（如 "尘嚣之上Ⅱ\n支线"）
            j = i + 1
            while j < n and j - i <= 5 and lines[j].strip() != SEP_LINE:
                j += 1
            if j < n and j > i + 1 and lines[j].strip() == SEP_LINE:
                title = " · ".join(ln.strip() for ln in lines[i + 1 : j] if ln.strip())
                headers.append((i + 1, title))
                i = j + 1
                continue
        i += 1

    if not headers:
        # 极少数无分隔线文件，整文件视为 1 节
        last_non_empty = n
        while last_non_empty > 1 and not lines[last_non_empty - 1].strip():
            last_non_empty -= 1
        return [("", 1, max(1, last_non_empty))]

    sections: List[Tuple[str, int, int]] = []
    for idx, (start_1, title) in enumerate(headers):
        next_start_0 = (headers[idx + 1][0] - 1) if idx + 1 < len(headers) else n
        end_1 = next_start_0
        while end_1 > start_1 and not lines[end_1 - 1].strip():
            end_1 -= 1
        sections.append((title, start_1, max(start_1, end_1)))
    return sections


def build_for_game(game: str) -> Dict[str, Any]:
    scenes_path = IR_DIR / game / "scenes_cn.jsonl"
    out_map_path = IR_DIR / game / "scene_source_map.json"
    summary_path = SUM_DIR / game / "section_summaries.jsonl"

    if not scenes_path.exists():
        raise FileNotFoundError(f"缺少 IR 文件: {scenes_path}")

    raw_cache: Dict[str, List[Tuple[str, int, int]]] = {}
    source_map: Dict[str, Dict[str, Any]] = {}
    total_scenes = 0
    missing_matches: List[str] = []
    title_mismatches: List[Dict[str, Any]] = []

    with scenes_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            scene = json.loads(line)
            total_scenes += 1
            sid = scene["scene_id"]
            rel = scene["source_rel_path"]
            sec_idx = int(scene["section_index"])
            sec_title = str(scene.get("section_title_raw", "")).strip()

            if rel not in raw_cache:
                raw_path = ROOT / rel
                if not raw_path.exists():
                    missing_matches.append(f"{sid}: 文件不存在 {rel}")
                    continue
                raw_cache[rel] = scan_raw_sections(raw_path)

            secs = raw_cache[rel]
            if sec_idx < 0 or sec_idx >= len(secs):
                # 兜底：尝试按标题匹配
                matched = [s for s in secs if s[0] == sec_title]
                if len(matched) == 1:
                    r_title, start_line, end_line = matched[0]
                else:
                    missing_matches.append(
                        f"{sid}: section_index={sec_idx} 越界 (raw 共 {len(secs)} 节), title={sec_title!r}"
                    )
                    continue
            else:
                r_title, start_line, end_line = secs[sec_idx]
                if r_title and sec_title and r_title != sec_title:
                    # 若顺序因空小节有偏移，尝试按标题精确匹配校验
                    title_mismatches.append(
                        {
                            "scene_id": sid,
                            "section_index": sec_idx,
                            "ir_title": sec_title,
                            "raw_title": r_title,
                            "raw_total": len(secs),
                        }
                    )

            if not (1 <= start_line <= end_line):
                missing_matches.append(f"{sid}: 非法行号 {start_line}-{end_line}")
                continue

            source_map[sid] = {
                "scene_id": sid,
                "game": game,
                "unit_id": scene["unit_id"],
                "section_index": sec_idx,
                "section_title_raw": sec_title,
                "source_rel_path": rel,
                "start_line": start_line,
                "end_line": end_line,
            }

    if missing_matches:
        print(f"[{game}] 未匹配 scene（前 10 条）:", file=sys.stderr)
        for m in missing_matches[:10]:
            print(f"  - {m}", file=sys.stderr)
        raise RuntimeError(f"[{game}] 存在 {len(missing_matches)} 条 scene 无法匹配原始 TXT 行号")

    # 如果存在因空小节剔除导致 section_index != raw_index 的情况，按 unit 内标题顺序精确对齐
    if title_mismatches:
        # 按 source_rel_path 分组重新用游标顺序匹配标题
        scenes_by_rel: Dict[str, List[Dict[str, Any]]] = {}
        with scenes_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                sc = json.loads(line)
                scenes_by_rel.setdefault(sc["source_rel_path"], []).append(sc)

        realigned = 0
        for rel, sc_list in scenes_by_rel.items():
            raw_secs = raw_cache[rel]
            sc_list.sort(key=lambda x: int(x["section_index"]))
            # 检查该文件是否涉及 mismatch
            rel_ids = {sc["scene_id"] for sc in sc_list}
            if not any(mm["scene_id"] in rel_ids for mm in title_mismatches):
                continue
            cursor = 0
            for sc in sc_list:
                sid = sc["scene_id"]
                sec_title = str(sc.get("section_title_raw", "")).strip()
                found_idx = None
                for j in range(cursor, len(raw_secs)):
                    if raw_secs[j][0] == sec_title:
                        found_idx = j
                        break
                if found_idx is not None:
                    _, start_line, end_line = raw_secs[found_idx]
                    source_map[sid]["start_line"] = start_line
                    source_map[sid]["end_line"] = end_line
                    cursor = found_idx + 1
                    realigned += 1
        print(f"[{game}] 检测到 {len(title_mismatches)} 处索引偏移（多因跳过空小节），已按标题顺序重对齐 {realigned} 条")

    out_map_path.write_text(
        json.dumps(source_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # 回填已有 section_summaries.jsonl（原地原子替换，保留全部已有字段）
    enriched = 0
    if summary_path.exists():
        tmp_path = summary_path.with_suffix(".jsonl.tmp")
        with summary_path.open("r", encoding="utf-8") as fin, tmp_path.open(
            "w", encoding="utf-8"
        ) as fout:
            for line in fin:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                info = source_map.get(rec.get("scene_id", ""))
                if info:
                    rec["source_rel_path"] = info["source_rel_path"]
                    rec["start_line"] = info["start_line"]
                    rec["end_line"] = info["end_line"]
                    enriched += 1
                fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
        tmp_path.replace(summary_path)

    print(
        f"[{game}] scene_source_map 完成: {len(source_map)}/{total_scenes} 场景已映射 -> {out_map_path} | "
        f"回填 section_summaries.jsonl: {enriched} 条"
    )
    return {
        "game": game,
        "total_scenes": total_scenes,
        "mapped_scenes": len(source_map),
        "raw_files": len(raw_cache),
        "enriched_summaries": enriched,
        "title_mismatches_realigned": len(title_mismatches),
    }


def main() -> int:
    results = []
    for game in ("gfl1", "gfl2"):
        results.append(build_for_game(game))
    print("SOURCE_MAP_DONE " + json.dumps(results, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
