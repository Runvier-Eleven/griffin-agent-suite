#!/usr/bin/env python3
"""构建《少女前线》GFL1 / GFL2 嵌入式知识库切片（JSONL）。

仅依赖 Python 3 标准库。读取：
  data/ir/{gfl1,gfl2}/scenes_cn.jsonl
  data/ir/{gfl1,gfl2}/manifest.json
  data/characters/{gfl1,gfl2}/<safe_name>/profile_raw.json
  data/characters/{gfl1,gfl2}/<safe_name>/experiences.jsonl
  data/characters/{gfl1,gfl2}/<safe_name>/speeches.jsonl
导出到：
  data/kb_export/gfl1/{story_chunks,character_memory_chunks,character_style_chunks}.jsonl
  data/kb_export/gfl2/{story_chunks,character_memory_chunks,character_style_chunks}.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
DATA_DIR = WORKSPACE / "data"
IR_DIR = DATA_DIR / "ir"
CHAR_DIR = DATA_DIR / "characters"
EXPORT_DIR = DATA_DIR / "kb_export"

GAMES = ("gfl1", "gfl2")
GAME_LABEL = {"gfl1": "GFL1", "gfl2": "GFL2"}

STORY_TARGET_MIN = 400
STORY_TARGET_SOFT = 600
STORY_TARGET_MAX = 800
STYLE_MAX_PER_CHARACTER = 60

_PUNCT_RE = re.compile(
    r"[\s，。！？、；：,.!?;:~～…—\-_·•()（）\[\]【】「」『』《》<>“”\"'‘’*%+/\\|=&^@#$`]"
)
_WS_RE = re.compile(r"\s+")

# 纯语气词 / 无信息副语言，过滤掉。
_FILLER_WORDS = {
    "嗯", "嗯嗯", "啊", "啊啊", "哦", "哦哦", "呃", "唔", "唉", "哎", "哈", "哈哈",
    "嘿", "嘿嘿", "喂", "是", "好", "不", "什么", "怎么", "那个", "这个", "诶",
    "欸", "喔", "噢", "呜", "呀", "哇", "呵", "呵呵", "哼", "切", "嘛", "啦",
}


def sha256_16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def write_jsonl_line(fh, obj: dict) -> None:
    fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def unique_ordered(items: Iterable[Optional[str]]) -> List[str]:
    seen = set()
    result: List[str] = []
    for item in items:
        if not item:
            continue
        s = str(item).strip()
        if not s or s in seen:
            continue
        seen.add(s)
        result.append(s)
    return result


def clean_field(value: Optional[str], fallback: str = "") -> str:
    if value is None:
        return fallback
    s = str(value).replace("\n", " ").replace("\r", " ").strip()
    return s or fallback


def make_anchor(
    game: str,
    type_label: str,
    unit_title: str,
    unit_id: str,
    section_title: str,
    characters: List[str],
) -> str:
    chars = ", ".join(characters) if characters else "无"
    return (
        f"[作品: {GAME_LABEL.get(game, game.upper())} | 类型: {type_label} | "
        f"单元: {clean_field(unit_title, unit_id)} ({unit_id}) | "
        f"小节: {clean_field(section_title, '未知小节')} | 角色: {chars}]"
    )


def make_chunk(
    *,
    chunk_id: str,
    game: str,
    view: str,
    category: str,
    unit_id: str,
    unit_title: str,
    section_title: str,
    timeline_order: int,
    speakers: List[str],
    primary_character: Optional[str],
    text: str,
    scene_id: Optional[str] = None,
    source_rel_path: Optional[str] = None,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
) -> dict:
    rec = {
        "chunk_id": chunk_id,
        "content_hash": sha256_16(text),
        "game": game,
        "view": view,
        "category": category,
        "unit_id": unit_id,
        "unit_title": unit_title,
        "section_title": section_title,
        "timeline_order": int(timeline_order) if timeline_order is not None else 0,
        "speakers": speakers,
        "primary_character": primary_character,
        "lang": "cn",
        "text": text,
        "char_count": len(text),
    }
    if scene_id:
        rec["scene_id"] = scene_id
    if source_rel_path:
        rec["source_rel_path"] = source_rel_path
    if start_line is not None:
        rec["start_line"] = int(start_line)
    if end_line is not None:
        rec["end_line"] = int(end_line)
    return rec


# ---------------------------------------------------------------------------
# 1. 全剧情场景切片
# ---------------------------------------------------------------------------

def render_story_turn(turn: dict) -> Tuple[Optional[str], str]:
    speaker = turn.get("speaker_norm") or turn.get("speaker_raw")
    text = turn.get("text_norm")
    if text is None or text == "":
        text = turn.get("text_raw") or ""
    text = str(text).strip()
    if not speaker:
        return None, text
    return str(speaker).strip(), f"{str(speaker).strip()}：{text}"


def iter_story_windows(lines: List[str]) -> Iterable[Tuple[int, int]]:
    """按对话轮次滑动窗口，目标 400-800 字，保留 2-3 轮重叠。"""
    n = len(lines)
    if n == 0:
        return
    total = sum(len(x) for x in lines)
    if total <= STORY_TARGET_MAX:
        yield 0, n
        return

    start = 0
    while start < n:
        end = start
        acc = 0
        while end < n:
            ln = len(lines[end])
            if acc > 0 and acc + ln > STORY_TARGET_MAX and acc >= STORY_TARGET_MIN:
                break
            acc += ln
            end += 1
            if acc >= STORY_TARGET_SOFT:
                break
        # 若窗口不足 400 字，在不突破 800 的前提下尽量继续纳入（不截断 turn）。
        while acc < STORY_TARGET_MIN and end < n:
            ln = len(lines[end])
            if acc > 0 and acc + ln > STORY_TARGET_MAX:
                break
            acc += ln
            end += 1
        yield start, end
        if end >= n:
            break
        window_len = end - start
        if window_len >= 6:
            overlap = 3
        elif window_len >= 3:
            overlap = 2
        else:
            overlap = 1
        new_start = end - overlap
        if new_start <= start:
            new_start = end
        start = new_start


def build_story_chunks(game: str, out_fh) -> Tuple[int, int, int]:
    scenes_path = IR_DIR / game / "scenes_cn.jsonl"
    unit_categories: Dict[str, str] = {}
    written = 0
    scenes_count = 0
    skipped_turns = 0
    if not scenes_path.exists():
        raise FileNotFoundError(f"找不到场景文件: {scenes_path}")

    source_map_path = IR_DIR / game / "scene_source_map.json"
    source_map = {}
    if source_map_path.exists():
        source_map = json.loads(source_map_path.read_text(encoding="utf-8"))

    with scenes_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            scene = json.loads(line)
            scenes_count += 1
            scene_id = scene.get("scene_id") or ""
            src_info = source_map.get(scene_id) or {}
            src_rel = src_info.get("source_rel_path") or scene.get("source_rel_path")
            src_start = src_info.get("start_line")
            src_end = src_info.get("end_line")
            game_val = scene.get("game") or game
            category = scene.get("category") or "other"
            unit_id = scene.get("unit_id") or ""
            unit_title = scene.get("unit_title_raw") or unit_id
            section_title = scene.get("section_title_raw") or ""
            timeline_order = int(scene.get("timeline_order") or 0)
            if unit_id:
                unit_categories[unit_id] = category

            turns = []
            for t in scene.get("turns") or []:
                if t.get("is_system_tip") is True or t.get("is_missing_translation") is True:
                    skipped_turns += 1
                    continue
                speaker, rendered = render_story_turn(t)
                if not rendered:
                    continue
                turns.append({
                    "turn_index": t.get("turn_index", len(turns)),
                    "speaker": speaker,
                    "rendered": rendered,
                })
            if not turns:
                continue

            lines = [t["rendered"] for t in turns]
            for part, (start, end) in enumerate(iter_story_windows(lines)):
                window_turns = turns[start:end]
                speakers = unique_ordered(t["speaker"] for t in window_turns)
                anchor = make_anchor(
                    game_val, category, unit_title, unit_id, section_title, speakers
                )
                body = "\n".join(t["rendered"] for t in window_turns)
                text = anchor + "\n" + body
                chunk_id = f"{scene_id or (game + ':' + unit_id)}:story:{part:04d}"
                chunk = make_chunk(
                    chunk_id=chunk_id,
                    game=game_val,
                    view="story",
                    category=category,
                    unit_id=unit_id,
                    unit_title=clean_field(unit_title, unit_id),
                    section_title=clean_field(section_title, ""),
                    timeline_order=timeline_order,
                    speakers=speakers,
                    primary_character=None,
                    text=text,
                    scene_id=scene_id or None,
                    source_rel_path=src_rel,
                    start_line=src_start,
                    end_line=src_end,
                )
                write_jsonl_line(out_fh, chunk)
                written += 1
    return written, scenes_count, skipped_turns


# ---------------------------------------------------------------------------
# 2. 角色亲历记忆切片
# ---------------------------------------------------------------------------

def format_excerpt(ex: dict) -> str:
    text = str(ex.get("text") or "").strip()
    if not text:
        return ""
    speaker = ex.get("speaker_norm")
    if ex.get("kind") == "narration" or not speaker:
        return text
    return f"{speaker}：{text}"


def split_lines_to_parts(
    lines: List[str], min_chars: int = STORY_TARGET_MIN, max_chars: int = STORY_TARGET_MAX
) -> List[List[str]]:
    """按整条经验片段分行切分，不截断单条 excerpt。"""
    if not lines:
        return []
    total = sum(len(x) for x in lines)
    if total <= max_chars:
        return [lines]
    parts: List[List[str]] = []
    n = len(lines)
    i = 0
    while i < n:
        acc = 0
        j = i
        while j < n:
            ln = len(lines[j])
            if acc > 0 and acc + ln > max_chars and acc >= min_chars:
                break
            acc += ln
            j += 1
            if acc >= STORY_TARGET_SOFT:
                break
        while acc < min_chars and j < n:
            ln = len(lines[j])
            if acc > 0 and acc + ln > max_chars:
                break
            acc += ln
            j += 1
        parts.append(lines[i:j])
        if j >= n:
            break
        i = j
    return parts


def build_memory_chunks(game: str, out_fh, unit_categories: Dict[str, str]) -> Tuple[int, int]:
    char_root = CHAR_DIR / game
    written = 0
    chars_with_chunks = 0
    if not char_root.is_dir():
        return 0, 0
    for char_dir in sorted(p for p in char_root.iterdir() if p.is_dir()):
        exp_path = char_dir / "experiences.jsonl"
        profile_path = char_dir / "profile_raw.json"
        if not exp_path.exists():
            continue
        name_cn = char_dir.name
        if profile_path.exists():
            try:
                profile = json.loads(profile_path.read_text(encoding="utf-8"))
                name_cn = profile.get("name_cn") or char_dir.name
            except Exception:
                profile = {}
        else:
            profile = {}
        safe_name = char_dir.name
        char_had = False
        with exp_path.open("r", encoding="utf-8") as fh:
            for row_idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                excerpts = row.get("excerpts") or []
                lines: List[str] = []
                excerpt_speakers: List[Optional[str]] = []
                for ex in excerpts:
                    rendered = format_excerpt(ex)
                    if rendered:
                        lines.append(rendered)
                        excerpt_speakers.append(ex.get("speaker_norm"))
                if not lines:
                    continue
                unit_id = row.get("unit_id") or str(row.get("scene_id") or "").split(":")[1:2]
                if isinstance(unit_id, list):
                    unit_id = unit_id[0] if unit_id else ""
                unit_title = row.get("unit_title_raw") or unit_id
                section_title = row.get("section_title_raw") or ""
                timeline_order = int(row.get("timeline_order") or 0)
                category = unit_categories.get(unit_id, "other")
                co_speakers = row.get("co_speakers") or []
                speakers = unique_ordered([name_cn] + list(co_speakers) + excerpt_speakers)
                parts = split_lines_to_parts(lines)
                for part_idx, part_lines in enumerate(parts):
                    anchor = make_anchor(
                        game, "角色记忆", unit_title, unit_id, section_title, speakers
                    )
                    body = "\n".join(part_lines)
                    text = anchor + "\n" + body
                    chunk_id = f"{game}:character_memory:{safe_name}:{row_idx:05d}:{part_idx:02d}"
                    chunk = make_chunk(
                        chunk_id=chunk_id,
                        game=game,
                        view="character_memory",
                        category=category,
                        unit_id=unit_id,
                        unit_title=clean_field(unit_title, unit_id),
                        section_title=clean_field(section_title, ""),
                        timeline_order=timeline_order,
                        speakers=speakers,
                        primary_character=name_cn,
                        text=text,
                    )
                    write_jsonl_line(out_fh, chunk)
                    written += 1
                    char_had = True

        # 追加 Tier 1 arc_dossier.json 分阶段角色传记记忆（支撑“轻卡 + 外部知识库查经历”）
        dossier_path = char_dir / "arc_dossier.json"
        if dossier_path.exists():
            try:
                dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                dossier = None
            if isinstance(dossier, dict):
                stages = dossier.get("stages") or []
                for s_idx, st in enumerate(stages):
                    if not isinstance(st, dict):
                        continue
                    st_title = clean_field(st.get("stage"), f"阶段 {s_idx + 1}")
                    st_summary = clean_field(st.get("summary"), "")
                    st_units = st.get("units") or []
                    if not st_summary:
                        continue
                    anchor = make_anchor(
                        game, "角色传记记忆", f"个人传记 ({safe_name})", safe_name, st_title, [name_cn]
                    )
                    lines_bio = [anchor, f"阶段经历：{st_summary}"]
                    if st_units:
                        lines_bio.append("涉及单元：" + ", ".join(str(u) for u in st_units))
                    text = "\n".join(lines_bio)
                    chunk = make_chunk(
                        chunk_id=f"{game}:character_memory:{safe_name}:bio_stage:{s_idx:02d}",
                        game=game,
                        view="character_memory",
                        category="biography",
                        unit_id=safe_name,
                        unit_title=f"个人传记 ({name_cn})",
                        section_title=st_title,
                        timeline_order=0,
                        speakers=[name_cn],
                        primary_character=name_cn,
                        text=text,
                    )
                    write_jsonl_line(out_fh, chunk)
                    written += 1
                    char_had = True

                # 人物转折与关系网汇总 chunk
                tp_list = dossier.get("key_turning_points") or []
                rel_list = dossier.get("relationships") or []
                if tp_list or rel_list:
                    anchor = make_anchor(
                        game, "角色传记记忆", f"个人传记 ({safe_name})", safe_name, "关键转折与人物关系", [name_cn]
                    )
                    lines_bio = [anchor]
                    if tp_list:
                        lines_bio.append("关键转折：" + "；".join(clean_field(str(x)) for x in tp_list if x))
                    if rel_list:
                        rel_strs = []
                        for r in rel_list:
                            if isinstance(r, dict):
                                t = clean_field(r.get("target") or r.get("name") or "")
                                rel = clean_field(r.get("relation") or r.get("note") or "")
                                if t:
                                    rel_strs.append(f"{t}（{rel}）" if rel else t)
                            else:
                                rel_strs.append(clean_field(str(r)))
                        if rel_strs:
                            lines_bio.append("核心关系：" + "；".join(rel_strs))
                    text = "\n".join(lines_bio)
                    chunk = make_chunk(
                        chunk_id=f"{game}:character_memory:{safe_name}:bio_overview",
                        game=game,
                        view="character_memory",
                        category="biography",
                        unit_id=safe_name,
                        unit_title=f"个人传记 ({name_cn})",
                        section_title="关键转折与人物关系",
                        timeline_order=0,
                        speakers=[name_cn],
                        primary_character=name_cn,
                        text=text,
                    )
                    write_jsonl_line(out_fh, chunk)
                    written += 1
                    char_had = True

        if char_had:
            chars_with_chunks += 1
    return written, chars_with_chunks


# ---------------------------------------------------------------------------
# 3. 角色台词风格样例切片
# ---------------------------------------------------------------------------

def meaningful_text(s: str) -> str:
    return _PUNCT_RE.sub("", s)


def is_valid_utterance(utterance: str) -> bool:
    u = utterance.strip()
    if not u:
        return False
    m = meaningful_text(u)
    if len(m) < 4:
        return False
    if m in _FILLER_WORDS:
        return False
    # 去掉语气词后仍几乎为空的短句过滤
    if len(m) <= 5 and all(ch in "嗯啊哦呃唔唉哎哈嘿喂呀哇呵哼" for ch in m):
        return False
    return True


def utterance_dedup_key(utterance: str) -> str:
    return _WS_RE.sub("", meaningful_text(utterance)).lower()


def format_context_item(item: dict, max_len: int = 180) -> str:
    speaker = item.get("speaker_norm")
    text = str(item.get("text_norm") or item.get("text_raw") or "").strip()
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "…"
    if not text:
        return ""
    if speaker:
        return f"{speaker}：{text}"
    return text


def score_speech(rec: dict, utterance: str, speaker_name: str) -> float:
    m = meaningful_text(utterance)
    n = len(m)
    score = 0.0
    # 长度适中、信息密度较高优先
    if 8 <= n <= 60:
        score += 24.0
    elif 6 <= n <= 100:
        score += 16.0
    elif n <= 160:
        score += 8.0
    else:
        score += 2.0
    score += min(n, 80) * 0.15

    before = rec.get("context_before") or []
    after = rec.get("context_after") or []
    if before:
        score += 6.0
        if any(
            (c.get("speaker_norm") and c.get("speaker_norm") != speaker_name)
            or not c.get("speaker_norm")
            for c in before
        ):
            score += 12.0
    if after:
        if any(
            c.get("speaker_norm") and c.get("speaker_norm") != speaker_name for c in after
        ):
            score += 8.0
        else:
            score += 2.0
    # 有明确对话对象/互动内容优先
    if "？" in utterance or "?" in utterance:
        score += 3.0
    if "！" in utterance or "!" in utterance:
        score += 1.0
    return score


def build_style_chunks(game: str, out_fh, unit_categories: Dict[str, str]) -> Tuple[int, int]:
    char_root = CHAR_DIR / game
    written = 0
    chars_with_chunks = 0
    if not char_root.is_dir():
        return 0, 0

    for char_dir in sorted(p for p in char_root.iterdir() if p.is_dir()):
        speech_path = char_dir / "speeches.jsonl"
        if not speech_path.exists():
            continue
        name_cn = char_dir.name
        profile_path = char_dir / "profile_raw.json"
        if profile_path.exists():
            try:
                profile = json.loads(profile_path.read_text(encoding="utf-8"))
                name_cn = profile.get("name_cn") or char_dir.name
            except Exception:
                pass
        safe_name = char_dir.name
        candidates: List[Tuple[float, int, dict, str]] = []
        with speech_path.open("r", encoding="utf-8") as fh:
            for row_idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                utterance = str(
                    rec.get("utterance_norm") or rec.get("utterance_raw") or ""
                ).strip()
                if not is_valid_utterance(utterance):
                    continue
                score = score_speech(rec, utterance, name_cn)
                candidates.append((score, row_idx, rec, utterance))

        # 高分优先，同时对完全相同台词去重（保留最高分那一条）
        candidates.sort(key=lambda x: (-x[0], x[1]))
        selected: List[Tuple[float, int, dict, str]] = []
        seen_keys = set()
        for cand in candidates:
            key = utterance_dedup_key(cand[3])
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            selected.append(cand)
            if len(selected) >= STYLE_MAX_PER_CHARACTER:
                break
        if not selected:
            continue
        # 选中的代表性样例按时间线排序输出，便于阅读与时间锁
        selected.sort(
            key=lambda x: (
                int(x[2].get("timeline_order") or 0),
                str(x[2].get("scene_id") or ""),
                int(x[2].get("turn_index") or 0),
                x[1],
            )
        )
        char_had = False
        for rank, (_score, row_idx, rec, utterance) in enumerate(selected):
            scene_id = rec.get("scene_id") or ""
            unit_id = rec.get("unit_id") or ""
            unit_title = rec.get("unit_title_raw") or unit_id
            section_title = rec.get("section_title_raw") or ""
            timeline_order = int(rec.get("timeline_order") or 0)
            category = unit_categories.get(unit_id, "other")
            before = rec.get("context_before") or []
            after = rec.get("context_after") or []
            ctx_lines: List[str] = []
            for c in before[-2:]:
                rendered = format_context_item(c)
                if rendered:
                    ctx_lines.append(f"前文：{rendered}")
            ctx_speakers = [c.get("speaker_norm") for c in before[-2:]]
            speakers = unique_ordered(
                [name_cn] + ctx_speakers + [c.get("speaker_norm") for c in after[:1]]
            )
            anchor = make_anchor(
                game, "角色台词", unit_title, unit_id, section_title, speakers
            )
            body_lines = ctx_lines + [f"{name_cn}：{utterance}"]
            for c in after[:1]:
                rendered = format_context_item(c)
                if rendered:
                    body_lines.append(f"后文：{rendered}")
            text = anchor + "\n" + "\n".join(body_lines)
            chunk_id = f"{game}:character_style:{safe_name}:{row_idx:05d}:{rank:03d}"
            chunk = make_chunk(
                chunk_id=chunk_id,
                game=game,
                view="character_style",
                category=category,
                unit_id=unit_id,
                unit_title=clean_field(unit_title, unit_id),
                section_title=clean_field(section_title, ""),
                timeline_order=timeline_order,
                speakers=speakers,
                primary_character=name_cn,
                text=text,
            )
            write_jsonl_line(out_fh, chunk)
            written += 1
            char_had = True
        if char_had:
            chars_with_chunks += 1
    return written, chars_with_chunks


def load_unit_categories(game: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    scenes_path = IR_DIR / game / "scenes_cn.jsonl"
    manifest_path = IR_DIR / game / "manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest, list):
                for item in manifest:
                    if item.get("unit_id") and item.get("category"):
                        result[item["unit_id"]] = item["category"]
        except Exception:
            pass
    if scenes_path.exists():
        with scenes_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    scene = json.loads(line)
                except json.JSONDecodeError:
                    continue
                uid = scene.get("unit_id")
                cat = scene.get("category")
                if uid and cat:
                    result[uid] = cat
    return result


def build_summary_chunks(game: str, out_fh, unit_categories: Dict[str, str]) -> Tuple[int, int, int]:
    """将已有 section_summaries.jsonl 与 unit_summaries.jsonl 导出为 view='summary' 切片。"""
    sum_dir = DATA_DIR / "summaries" / game
    sec_path = sum_dir / "section_summaries.jsonl"
    unit_path = sum_dir / "unit_summaries.jsonl"
    source_map_path = IR_DIR / game / "scene_source_map.json"
    source_map = {}
    if source_map_path.exists():
        source_map = json.loads(source_map_path.read_text(encoding="utf-8"))

    written = 0
    sec_count = 0
    unit_count = 0

    if sec_path.exists():
        with sec_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                sid = rec.get("scene_id") or ""
                uid = rec.get("unit_id") or ""
                utitle = clean_field(rec.get("unit_title"), uid)
                stitle = clean_field(rec.get("section_title"), "")
                cat = unit_categories.get(uid, "other")
                t_order = int(rec.get("timeline_order") or 0)
                ca = rec.get("character_actions") or {}
                speakers = unique_ordered(ca.keys()) if isinstance(ca, dict) else []
                src_info = source_map.get(sid) or {}
                src_rel = rec.get("source_rel_path") or src_info.get("source_rel_path")
                src_start = rec.get("start_line") or src_info.get("start_line")
                src_end = rec.get("end_line") or src_info.get("end_line")

                anchor = make_anchor(game, "小节梗概", utitle, uid, stitle, speakers)
                parts = [anchor, f"梗概：{clean_field(rec.get('summary'))}"]
                ke = rec.get("key_events") or []
                if ke:
                    parts.append("关键事件：" + "；".join(clean_field(x) for x in ke if x))
                if isinstance(ca, dict) and ca:
                    parts.append(
                        "角色行为：" + "；".join(f"{k}：{clean_field(v)}" for k, v in ca.items() if v)
                    )
                text = "\n".join(parts)
                chunk = make_chunk(
                    chunk_id=f"{sid}:summary",
                    game=game,
                    view="summary",
                    category=cat,
                    unit_id=uid,
                    unit_title=utitle,
                    section_title=stitle,
                    timeline_order=t_order,
                    speakers=speakers,
                    primary_character=None,
                    text=text,
                    scene_id=sid or None,
                    source_rel_path=src_rel,
                    start_line=src_start,
                    end_line=src_end,
                )
                write_jsonl_line(out_fh, chunk)
                written += 1
                sec_count += 1

    if unit_path.exists():
        with unit_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                uid = rec.get("unit_id") or ""
                utitle = clean_field(rec.get("unit_title"), uid)
                cat = rec.get("category") or unit_categories.get(uid, "other")
                t_order = int(rec.get("timeline_order") or 0)
                arcs = rec.get("main_cast_arcs") or {}
                speakers = unique_ordered(arcs.keys()) if isinstance(arcs, dict) else []
                raw_rel = f"02_全剧情电子书合集_EPUB_PDF_TXT/{game}/{uid}/{uid}.cn.txt"
                src_rel = raw_rel if (WORKSPACE / raw_rel).exists() else None
                anchor = make_anchor(game, "单元总纲", utitle, uid, "全单元总纲", speakers)
                parts = [anchor, f"总纲：{clean_field(rec.get('overview'))}"]
                tp = rec.get("turning_points") or []
                if tp:
                    parts.append("转折点：" + "；".join(clean_field(x) for x in tp if x))
                text = "\n".join(parts)
                chunk = make_chunk(
                    chunk_id=f"{game}:{uid}:unit_summary",
                    game=game,
                    view="summary",
                    category=cat,
                    unit_id=uid,
                    unit_title=utitle,
                    section_title="全单元总纲",
                    timeline_order=t_order,
                    speakers=speakers,
                    primary_character=None,
                    text=text,
                    scene_id=None,
                    source_rel_path=src_rel,
                )
                write_jsonl_line(out_fh, chunk)
                written += 1
                unit_count += 1

    return written, sec_count, unit_count


def build_game(game: str) -> dict:
    out_dir = EXPORT_DIR / game
    out_dir.mkdir(parents=True, exist_ok=True)
    stats = {"game": game, "files": {}}

    # 预先扫描 unit -> category 映射，供角色切片使用
    t0 = time.time()
    unit_categories = load_unit_categories(game)

    story_path = out_dir / "story_chunks.jsonl"
    with story_path.open("w", encoding="utf-8") as fh:
        written, scenes_count, skipped_turns = build_story_chunks(game, fh)
    stats["files"]["story_chunks.jsonl"] = {
        "rows": written,
        "bytes": story_path.stat().st_size,
        "scenes": scenes_count,
        "skipped_turns": skipped_turns,
    }
    print(
        f"[{game}] story_chunks.jsonl: {written:,} chunks "
        f"({story_path.stat().st_size / 1024 / 1024:.2f} MiB, "
        f"scenes={scenes_count:,}, skipped_turns={skipped_turns:,})",
        flush=True,
    )

    memory_path = out_dir / "character_memory_chunks.jsonl"
    with memory_path.open("w", encoding="utf-8") as fh:
        written, chars = build_memory_chunks(game, fh, unit_categories)
    stats["files"]["character_memory_chunks.jsonl"] = {
        "rows": written,
        "bytes": memory_path.stat().st_size,
        "characters": chars,
    }
    print(
        f"[{game}] character_memory_chunks.jsonl: {written:,} chunks "
        f"({memory_path.stat().st_size / 1024 / 1024:.2f} MiB, characters={chars:,})",
        flush=True,
    )

    style_path = out_dir / "character_style_chunks.jsonl"
    with style_path.open("w", encoding="utf-8") as fh:
        written, chars = build_style_chunks(game, fh, unit_categories)
    stats["files"]["character_style_chunks.jsonl"] = {
        "rows": written,
        "bytes": style_path.stat().st_size,
        "characters": chars,
    }
    print(
        f"[{game}] character_style_chunks.jsonl: {written:,} chunks "
        f"({style_path.stat().st_size / 1024 / 1024:.2f} MiB, characters={chars:,})",
        flush=True,
    )

    summary_path = out_dir / "summary_chunks.jsonl"
    with summary_path.open("w", encoding="utf-8") as fh:
        written, sec_cnt, unit_cnt = build_summary_chunks(game, fh, unit_categories)
    stats["files"]["summary_chunks.jsonl"] = {
        "rows": written,
        "bytes": summary_path.stat().st_size,
        "section_summaries": sec_cnt,
        "unit_summaries": unit_cnt,
    }
    print(
        f"[{game}] summary_chunks.jsonl: {written:,} chunks "
        f"({summary_path.stat().st_size / 1024 / 1024:.2f} MiB, "
        f"sections={sec_cnt:,}, units={unit_cnt:,})",
        flush=True,
    )
    stats["elapsed_sec"] = round(time.time() - t0, 2)
    print(f"[{game}] 完成，用时 {stats['elapsed_sec']}s", flush=True)
    return stats


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出 GFL1/GFL2 知识库切片 JSONL")
    parser.add_argument(
        "--game",
        choices=("gfl1", "gfl2", "all"),
        default="all",
        help="要导出的作品，默认 all",
    )
    args = parser.parse_args(argv)
    games = GAMES if args.game == "all" else (args.game,)

    t_start = time.time()
    all_stats = []
    for game in games:
        all_stats.append(build_game(game))
    print(f"\n全部导出完成，总用时 {time.time() - t_start:.2f}s")
    for s in all_stats:
        print(f"  - {s['game']}: {json.dumps(s['files'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
