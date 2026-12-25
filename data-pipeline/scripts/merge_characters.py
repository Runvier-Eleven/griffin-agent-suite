#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""角色别名发现、审核映射应用与校验（少女前线 GFL1/GFL2）。

用法：
  python3 scripts/merge_characters.py --discover
  python3 scripts/merge_characters.py --execute
  python3 scripts/merge_characters.py --verify

仅依赖 Python 3 标准库；不修改原始语料目录中的任何文件。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import shutil
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
DATA_DIR = WORKSPACE / "data"
IR_DIR = DATA_DIR / "ir"
CHAR_DIR = DATA_DIR / "characters"
CORPUS_DIR = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"

GAMES = ("gfl1", "gfl2")

# 标点/空白归一化：用于 punct_case 与后续包含/模糊比较。
_PUNCT_RE = re.compile(
    r"[\s\-\.\·\u00b7•_（）()\[\]【】「」『』《》<>“”\"'‘’!?？！:：,，/\\|]"
)
_EN_PUNCT_RE = re.compile(r"[\s\-\.\·\u00b7•_:/()（）\[\]【】「」『』《》<>“”\"'‘’!?？！,，]")


def log(status: str, msg: str) -> None:
    print(f"[{status}] {msg}", flush=True)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any, *, sort_keys: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=sort_keys)
        f.write("\n")


def iter_jsonl(path: Path) -> Iterable[dict]:
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def norm_punct(name: str) -> str:
    return _PUNCT_RE.sub("", unicodedata.normalize("NFKC", str(name))).lower()


def norm_en(name: Any) -> str:
    if not name:
        return ""
    return _EN_PUNCT_RE.sub("", unicodedata.normalize("NFKC", str(name))).lower()


def is_ascii_alnum(s: str) -> bool:
    return bool(s) and all(("a" <= ch <= "z") or ("0" <= ch <= "9") for ch in s)


def is_subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


# ---------------------------------------------------------------------------
# 数据装载
# ---------------------------------------------------------------------------

def load_game_data(game: str) -> Dict[str, Any]:
    cdir = CHAR_DIR / game
    idir = IR_DIR / game
    index = read_json(cdir / "_index.json")
    same = {e["name_cn"]: e for e in index}
    by_dir = {e["dir_name"]: e for e in index}
    bm = read_json(idir / "bilingual_speaker_map.json")
    stats_list = read_json(idir / "speaker_stats.json")
    stats = {s["speaker_norm"]: s for s in stats_list}
    manifest = read_json(idir / "manifest.json")
    unit_order = {m["unit_id"]: m.get("timeline_order", 0) for m in manifest}
    return {
        "game": game,
        "char_dir": cdir,
        "ir_dir": idir,
        "index": index,
        "by_name": same,
        "by_dir": by_dir,
        "bm": bm,
        "stats_list": stats_list,
        "stats": stats,
        "manifest": manifest,
        "unit_order": unit_order,
    }


def profile_for(data: Dict[str, Any], name: str) -> dict:
    entry = data["by_name"].get(name)
    if not entry:
        return {}
    p = data["char_dir"] / entry["dir_name"] / "profile_raw.json"
    if p.exists():
        try:
            return read_json(p)
        except Exception:
            return {}
    return {}


def sample_speeches_for(data: Dict[str, Any], name: str, limit: int = 2) -> List[dict]:
    entry = data["by_name"].get(name)
    if not entry:
        return []
    sp_path = data["char_dir"] / entry["dir_name"] / "speeches.jsonl"
    if not sp_path.exists():
        return []
    picked: List[dict] = []
    seen: Set[str] = set()
    try:
        with sp_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f):
                if lineno > 200 and picked:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                utter = str(rec.get("utterance_norm") or rec.get("utterance_raw") or "").strip()
                utter = re.sub(r"\s+", " ", utter)
                if len(utter) < 4:
                    continue
                key = utter[:40]
                if key in seen:
                    continue
                seen.add(key)
                picked.append({
                    "scene_id": rec.get("scene_id"),
                    "unit_id": rec.get("unit_id"),
                    "utterance": utter[:140] + ("…" if len(utter) > 140 else ""),
                })
                if len(picked) >= limit:
                    break
    except Exception:
        pass
    return picked


def member_payload(data: Dict[str, Any], name: str) -> dict:
    entry = data["by_name"].get(name, {})
    st = data["stats"].get(name, {})
    bm = data["bm"].get(name, {})
    prof = profile_for(data, name)
    top_en = bm.get("top_en") or entry.get("name_en") or prof.get("name_en")
    units = st.get("units") or prof.get("units") or []
    return {
        "name": name,
        "dir_name": entry.get("dir_name", name),
        "dialogue_turns": st.get("dialogue_turns", entry.get("dialogue_turns", 0)),
        "top_en": top_en,
        "units_sample": list(units[:5]),
        "sample_speeches": sample_speeches_for(data, name),
    }


# ---------------------------------------------------------------------------
# 阶段 A：发现候选
# ---------------------------------------------------------------------------

def discover_game(game: str) -> dict:
    data = load_game_data(game)
    names = [e["name_cn"] for e in data["index"]]
    name_set = set(names)

    # 归类候选时间/空间开销
    edges: Dict[Tuple[str, str], Set[str]] = defaultdict(set)

    def add_edge(a: str, b: str, signal: str) -> None:
        if a == b or a not in name_set or b not in name_set:
            return
        if a > b:
            a, b = b, a
        edges[(a, b)].add(signal)

    # 1) punct_case
    by_norm: Dict[str, List[str]] = defaultdict(list)
    for n in names:
        key = norm_punct(n)
        if key:
            by_norm[key].append(n)
    for group in by_norm.values():
        if len(group) < 2:
            continue
        s = sorted(group)
        for i in range(len(s)):
            for j in range(i + 1, len(s)):
                add_edge(s[i], s[j], "punct_case")

    # 2) shared_en
    by_en: Dict[str, List[str]] = defaultdict(list)
    for n in names:
        en = data["bm"].get(n, {}).get("top_en") or data["by_name"][n].get("name_en")
        key = norm_en(en)
        if key:
            by_en[key].append(n)
    for group in by_en.values():
        if len(group) < 2:
            continue
        s = sorted(group)
        for i in range(len(s)):
            for j in range(i + 1, len(s)):
                add_edge(s[i], s[j], "shared_en")

    # 3) affix_mod：包含/简称/心智升级后缀/ASCII 缩写子序列
    normed = {n: norm_punct(n) for n in names}
    for i in range(len(names)):
        a = names[i]
        na = normed[a]
        if not na:
            continue
        for j in range(i + 1, len(names)):
            b = names[j]
            nb = normed[b]
            if not nb or na == nb:
                continue
            short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
            matched = False
            if len(short) >= 2 and short in long_:
                matched = True
            elif is_ascii_alnum(short) and is_ascii_alnum(long_):
                # 允许型号前缀（如 M4 / M16 / HK 等）之后的简称子序列，
                # 例如 M4 SOPMOD II -> m4sopmodii 与 SOPII -> sopii。
                variants = [long_]
                m_pref = re.match(r"^[a-z]{1,3}\d+", long_)
                if m_pref and len(m_pref.group(0)) < len(long_):
                    variants.append(long_[len(m_pref.group(0)):])
                for cand in variants:
                    if (
                        len(short) >= 3
                        and len(short) / len(cand) >= 0.40
                        and short[0] == cand[0]
                        and is_subsequence(short, cand)
                    ):
                        matched = True
                        break
            if matched:
                add_edge(a, b, "affix_mod")

    # 4) fuzzy_sim：归一化长度 >= 3 且 SequenceMatcher >= 0.78
    eligible = [(n, normed[n]) for n in names if len(normed[n]) >= 3]
    for i in range(len(eligible)):
        a, na = eligible[i]
        for j in range(i + 1, len(eligible)):
            b, nb = eligible[j]
            if na == nb:
                continue
            # 快速排除长度差异过大者，同时保持 SequenceMatcher 语义
            if difflib.SequenceMatcher(None, na, nb).ratio() >= 0.78:
                add_edge(a, b, "fuzzy_sim")

    # 用并查集聚合成候选组
    parent = {n: n for n in names}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for a, b in edges:
        union(a, b)

    comp_members: Dict[str, List[str]] = defaultdict(list)
    for n in names:
        comp_members[find(n)].append(n)

    comp_signals: Dict[str, Set[str]] = defaultdict(set)
    comp_pairs: Dict[str, List[dict]] = defaultdict(list)
    for (a, b), sigs in edges.items():
        root = find(a)
        comp_signals[root].update(sigs)
        comp_pairs[root].append({"pair": [a, b], "signals": sorted(sigs)})

    groups = []
    for root, members in comp_members.items():
        if len(members) < 2:
            continue
        members_sorted = sorted(members)
        groups.append({
            "members": [member_payload(data, n) for n in members_sorted],
            "signals": sorted(comp_signals[root]),
            "edges": sorted(comp_pairs[root], key=lambda x: x["pair"]),
        })
    # 稳定排序：先按成员数降序，再按成员名
    groups.sort(key=lambda g: (-len(g["members"]), [m["name"] for m in g["members"]]))

    signal_counts: Counter = Counter()
    for sigs in edges.values():
        for s in sigs:
            signal_counts[s] += 1
    for idx, g in enumerate(groups, 1):
        g["candidate_id"] = f"{game}-C{idx:03d}"

    payload = {
        "game": game,
        "character_count": len(names),
        "candidate_count": len(groups),
        "edge_count": len(edges),
        "signal_edge_counts": dict(sorted(signal_counts.items())),
        "candidates": groups,
    }
    out_path = data["ir_dir"] / "alias_candidates.json"
    write_json(out_path, payload)
    log("DISCOVER", f"{game}: 候选组 {len(groups)}，边 {len(edges)} -> {out_path.relative_to(WORKSPACE)}")
    return payload


# ---------------------------------------------------------------------------
# 映射表校验
# ---------------------------------------------------------------------------

def validate_alias_map(game: str, alias_map: Any, data: Dict[str, Any], *, allow_applied: bool = False) -> List[dict]:
    """校验并返回规范化后的合并规格列表；发现错误直接抛 SystemExit。"""
    errors: List[str] = []

    def err(msg: str) -> None:
        errors.append(msg)

    if not isinstance(alias_map, dict):
        raise SystemExit(f"{game} character_alias_map.json 顶层必须是 JSON 对象")
    if alias_map.get("game") != game:
        err(f"game 字段={alias_map.get('game')!r}，期望 {game!r}")
    merges_raw = alias_map.get("merges")
    rejected_raw = alias_map.get("rejected", [])
    if not isinstance(merges_raw, list):
        err("merges 必须为数组")
        merges_raw = []
    if not isinstance(rejected_raw, list):
        err("rejected 必须为数组")
        rejected_raw = []

    names = set(data["by_name"].keys())
    protected = {
        e["name_cn"] for e in data["index"] if e.get("forced_doll_profile")
    }
    if game == "gfl2" and len(protected) != 69:
        err(f"gfl2 受保护 g2-doll 角色数={len(protected)}，期望 69")

    alias_to_canon: Dict[str, str] = {}
    alias_reason: Dict[str, str] = {}
    canonicals: Set[str] = set()
    normalized: List[dict] = []
    for idx, m in enumerate(merges_raw):
        if not isinstance(m, dict):
            err(f"merges[{idx}] 不是对象")
            continue
        canonical = m.get("canonical")
        aliases = m.get("aliases")
        reason = m.get("reason", "")
        if not isinstance(canonical, str) or not canonical:
            err(f"merges[{idx}] canonical 非空字符串缺失")
            continue
        if not isinstance(aliases, list) or not aliases or not all(isinstance(a, str) and a for a in aliases):
            err(f"merges[{idx}] aliases 必须是非空字符串数组")
            continue
        if canonical not in names:
            err(f"merges[{idx}] canonical={canonical!r} 不在角色索引中")
        if canonical in aliases:
            err(f"merges[{idx}] canonical 不能同时作为 alias：{canonical!r}")
        if canonical in canonicals:
            err(f"merges[{idx}] canonical 重复：{canonical!r}")
        canonicals.add(canonical)
        if canonical in protected and any(a in protected for a in aliases):
            err(f"merges[{idx}] 试图合并两个 g2-doll 独立人形：{canonical!r} <- {aliases}")
        for a in aliases:
            if a not in names and not allow_applied:
                err(f"merges[{idx}] alias={a!r} 不在角色索引中")
            if a in protected:
                err(f"merges[{idx}] alias={a!r} 是受保护的 g2-doll 独立人形，禁止删除")
            if a in canonicals:
                err(f"merges[{idx}] alias={a!r} 同时是另一组 canonical")
            if a in canonicals and a != canonical:
                err(f"merges[{idx}] alias 与其他 canonical 冲突：{a!r}")
            if a in alias_to_canon:
                err(f"merges[{idx}] alias 重复出现在多组：{a!r}")
            alias_to_canon[a] = canonical
            alias_reason[a] = str(reason or "")
        normalized.append({
            "canonical": canonical,
            "aliases": list(dict.fromkeys(aliases)),
            "reason": str(reason or ""),
            "confidence": m.get("confidence", "high"),
        })
    # 环检测（canonical 是否成为别的 alias）
    for a, c in alias_to_canon.items():
        if a in canonicals:
            err(f"存在交叉/环：{a!r} 是 alias，同时又被声明为 canonical")
    seen: Set[str] = set()
    for alias in alias_to_canon:
        trail: Set[str] = set()
        cur = alias
        while cur in alias_to_canon:
            if cur in trail:
                err(f"检测到别名合并环：{alias!r}")
                break
            trail.add(cur)
            cur = alias_to_canon[cur]
        if cur in seen:
            pass
        seen.add(cur)

    # rejected 基本检查
    rejected_names: Set[str] = set()
    for idx, r in enumerate(rejected_raw):
        if not isinstance(r, dict):
            err(f"rejected[{idx}] 不是对象")
            continue
        members = r.get("members")
        if not isinstance(members, list) or len(members) < 2:
            err(f"rejected[{idx}] members 至少应包含 2 个成员")
        else:
            for n in members:
                if not isinstance(n, str) or not n:
                    err(f"rejected[{idx}] 成员名非法")
                else:
                    rejected_names.add(n)
        if not isinstance(r.get("reason"), str) or not r.get("reason", "").strip():
            err(f"rejected[{idx}] 缺少 reason")

    if errors:
        for e in errors:
            print(f"[FAIL] {game} alias map: {e}")
        raise SystemExit(f"{game} character_alias_map.json 校验失败（{len(errors)} 项）")

    return normalized


def load_alias_map(game: str, data: Dict[str, Any], *, allow_applied: bool = False) -> Tuple[dict, List[dict]]:
    path = data["ir_dir"] / "character_alias_map.json"
    if not path.exists():
        raise SystemExit(f"缺少映射表：{path}")
    raw = read_json(path)
    merges = validate_alias_map(game, raw, data, allow_applied=allow_applied)
    return raw, merges


# ---------------------------------------------------------------------------
# 阶段 C：应用合并
# ---------------------------------------------------------------------------

def scene_speaker_raw_hash_and_turns(path: Path) -> Tuple[str, int, int, int]:
    """返回 (speaker_raw+text_raw? 的 sound hash, 总 turn 数, dialogue turn 数, scene 数)。

    为保证 --verify 可验证 speaker_raw 零变动，对每条 turn 的 (scene_id, turn_index,
    speaker_raw, text_raw) 做流式哈希；合并过程绝不修改这四个值。
    """
    h = hashlib.sha256()
    total_turns = 0
    dialogue_turns = 0
    scenes = 0
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            sc = json.loads(line)
            scenes += 1
            sid = sc.get("scene_id", "")
            for t in sc.get("turns", []):
                total_turns += 1
                if t.get("type") == "dialogue":
                    dialogue_turns += 1
                h.update(json.dumps([
                    sid,
                    t.get("turn_index"),
                    t.get("type"),
                    t.get("speaker_raw"),
                    t.get("text_raw"),
                    t.get("text_norm"),
                ], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                h.update(b"\n")
    return h.hexdigest(), total_turns, dialogue_turns, scenes


def merge_bilingual_map(
    bm: Dict[str, Any],
    merges: List[dict],
    alias_to_canon: Dict[str, str],
) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    # 先深拷贝非别名条目
    for k, v in bm.items():
        if k in alias_to_canon:
            continue
        result[k] = {
            "top_en": v.get("top_en"),
            "candidates": dict(v.get("candidates", {})),
            "total_cooccurrence": v.get("total_cooccurrence", sum(v.get("candidates", {}).values())),
        }
    for m in merges:
        c = m["canonical"]
        aliases = m["aliases"]
        cand_counter: Counter = Counter()
        total = 0
        if c in result:
            cand_counter.update(result[c].get("candidates", {}))
            total += int(result[c].get("total_cooccurrence", 0) or 0)
        for a in aliases:
            entry = bm.get(a)
            if entry:
                cand_counter.update(entry.get("candidates", {}))
                total += int(entry.get("total_cooccurrence", 0) or 0)
        if cand_counter:
            ordered = sorted(cand_counter.items(), key=lambda kv: (-kv[1], kv[0]))
            result[c] = {
                "top_en": ordered[0][0],
                "candidates": {k: v for k, v in ordered},
                "total_cooccurrence": total,
            }
    return result


def compute_speaker_stats(
    data: Dict[str, Any],
    speaker_turns: Counter,
    speaker_chars: Counter,
    speaker_units: Dict[str, Set[str]],
    speaker_raw_aliases: Dict[str, Set[str]],
    co_counter: Dict[str, Counter],
    bm: Dict[str, Any],
) -> List[dict]:
    unit_order = data["unit_order"]
    out: List[dict] = []
    for sp in speaker_turns:
        units_sorted = sorted(speaker_units[sp], key=lambda u: (unit_order.get(u, 0), u))
        en_candidates = bm.get(sp, {}).get("candidates", {})
        top_inter = [
            {"speaker_norm": other, "cooccurrence_scenes": cnt}
            for other, cnt in sorted(co_counter.get(sp, Counter()).items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        ]
        out.append({
            "speaker_norm": sp,
            "raw_aliases": sorted(speaker_raw_aliases.get(sp, set())),
            "en_aliases": [k for k, _ in sorted(en_candidates.items(), key=lambda kv: (-kv[1], kv[0]))],
            "dialogue_turns": int(speaker_turns[sp]),
            "total_chars": int(speaker_chars[sp]),
            "unit_count": len(units_sorted),
            "units": units_sorted,
            "top_interlocutors": top_inter,
        })
    out.sort(key=lambda x: (-x["dialogue_turns"], -x["total_chars"], x["speaker_norm"]))
    return out


def apply_scenes_merge(
    game: str,
    scenes_path: Path,
    alias_to_canon: Dict[str, str],
    alias_reason: Dict[str, str],
    data: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], int, Dict[str, int]]:
    """流式更新 scenes_cn.jsonl，并同步累计新 speaker 统计。"""
    tmp_path = scenes_path.with_suffix(".jsonl.tmp")
    speaker_turns: Counter = Counter()
    speaker_chars: Counter = Counter()
    speaker_units: Dict[str, Set[str]] = defaultdict(set)
    speaker_raw_aliases: Dict[str, Set[str]] = defaultdict(set)
    co_counter: Dict[str, Counter] = defaultdict(Counter)
    affected_by_alias: Dict[str, int] = defaultdict(int)
    affected_total = 0
    total_turns = 0
    dialogue_turns = 0
    raw_hash = hashlib.sha256()
    eligible: Counter = Counter()

    with scenes_path.open("r", encoding="utf-8") as fin, tmp_path.open("w", encoding="utf-8") as fout:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            sc = json.loads(line)
            sid = sc.get("scene_id", "")
            unit_id = sc.get("unit_id")
            sp_set: Set[str] = set()
            for t in sc.get("turns", []):
                total_turns += 1
                raw_hash.update(json.dumps([
                    sid,
                    t.get("turn_index"),
                    t.get("type"),
                    t.get("speaker_raw"),
                    t.get("text_raw"),
                    t.get("text_norm"),
                ], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                raw_hash.update(b"\n")
                if t.get("type") == "dialogue":
                    dialogue_turns += 1
                sp = t.get("speaker_norm")
                if sp in alias_to_canon:
                    orig = sp
                    canon = alias_to_canon[orig]
                    t["speaker_norm"] = canon
                    if t.get("speaker_merged_from"):
                        prev = t["speaker_merged_from"]
                        if isinstance(prev, list):
                            if orig not in prev:
                                prev.append(orig)
                        elif prev != orig:
                            t["speaker_merged_from"] = [prev, orig]
                    else:
                        t["speaker_merged_from"] = orig
                    t["speaker_merge_reason"] = alias_reason.get(orig, "")
                    affected_total += 1
                    affected_by_alias[orig] += 1
                    sp = canon
                if t.get("type") == "dialogue" and sp:
                    speaker_turns[sp] += 1
                    speaker_chars[sp] += len(t.get("text_raw") or "")
                    speaker_units[sp].add(unit_id)
                    if t.get("speaker_raw") is not None:
                        speaker_raw_aliases[sp].add(t["speaker_raw"])
                    sp_set.add(sp)
                    if not t.get("is_system_tip") and not t.get("is_missing_translation"):
                        eligible[sp] += 1
            sp_list = sorted(sp_set)
            for a in sp_list:
                for b in sp_list:
                    if a != b:
                        co_counter[a][b] += 1
            fout.write(json.dumps(sc, ensure_ascii=False) + "\n")
    tmp_path.replace(scenes_path)
    stats_ctx = {
        "speaker_turns": speaker_turns,
        "speaker_chars": speaker_chars,
        "speaker_units": speaker_units,
        "speaker_raw_aliases": speaker_raw_aliases,
        "co_counter": co_counter,
        "eligible": eligible,
        "total_turns": total_turns,
        "dialogue_turns": dialogue_turns,
        "raw_hash": raw_hash.hexdigest(),
        "affected_total": affected_total,
        "affected_by_alias": dict(affected_by_alias),
    }
    return stats_ctx, stats_ctx, affected_total, dict(affected_by_alias)


def normalize_alias_refs_in_obj(obj: Any, alias_to_canon: Dict[str, str]) -> None:
    """在已合并角色记录中把 alias 的 speaker_norm 归一到 canonical。"""
    if isinstance(obj, list):
        for item in obj:
            normalize_alias_refs_in_obj(item, alias_to_canon)
    elif isinstance(obj, dict):
        sp = obj.get("speaker_norm")
        if isinstance(sp, str) and sp in alias_to_canon:
            obj["speaker_norm"] = alias_to_canon[sp]
        for k, v in obj.items():
            if k in ("speech_utterance", "utterance_raw", "utterance_norm", "text"):
                continue
            if isinstance(v, (dict, list)):
                normalize_alias_refs_in_obj(v, alias_to_canon)


def merge_speeches_files(files: List[Path], alias_to_canon: Dict[str, str]) -> List[dict]:
    seen: Set[Tuple[Any, ...]] = set()
    rows: List[dict] = []
    for fp in files:
        if not fp.exists():
            continue
        for rec in iter_jsonl(fp):
            key = (
                rec.get("scene_id"),
                rec.get("turn_index"),
                rec.get("utterance_raw"),
                rec.get("utterance_norm"),
            )
            if key in seen:
                continue
            seen.add(key)
            normalize_alias_refs_in_obj(rec, alias_to_canon)
            rows.append(rec)
    rows.sort(key=lambda r: (
        int(r.get("timeline_order") or 0),
        str(r.get("scene_id") or ""),
        int(r.get("turn_index") or 0),
        str(r.get("utterance_raw") or ""),
    ))
    return rows


def merge_experiences_files(files: List[Path], alias_to_canon: Dict[str, str]) -> List[dict]:
    by_scene: Dict[str, dict] = {}
    for fp in files:
        if not fp.exists():
            continue
        for rec in iter_jsonl(fp):
            sid = str(rec.get("scene_id") or "")
            if sid not in by_scene:
                new_rec = json.loads(json.dumps(rec, ensure_ascii=False))
                new_rec["excerpts"] = []
                new_rec["co_speakers"] = []
                new_rec["turn_count_self"] = 0
                by_scene[sid] = new_rec
            dst = by_scene[sid]
            dst["turn_count_self"] = int(dst.get("turn_count_self", 0)) + int(rec.get("turn_count_self", 0))
            # co_speakers 归一 + 去重保序
            merged_co: List[str] = []
            seen_co: Set[str] = set()
            for s in list(dst.get("co_speakers", [])) + list(rec.get("co_speakers", [])):
                if not isinstance(s, str):
                    continue
                s = alias_to_canon.get(s, s)
                if s in seen_co:
                    continue
                seen_co.add(s)
                merged_co.append(s)
            dst["co_speakers"] = merged_co
            # excerpts 去重合并
            existing = dst["excerpts"]
            keys = {
                (e.get("turn_index"), e.get("kind"), e.get("speaker_norm"), e.get("text"))
                for e in existing
            }
            for e in rec.get("excerpts", []):
                e2 = json.loads(json.dumps(e, ensure_ascii=False))
                sp = e2.get("speaker_norm")
                if isinstance(sp, str) and sp in alias_to_canon:
                    e2["speaker_norm"] = alias_to_canon[sp]
                k = (e2.get("turn_index"), e2.get("kind"), e2.get("speaker_norm"), e2.get("text"))
                if k in keys:
                    continue
                keys.add(k)
                existing.append(e2)
            existing.sort(key=lambda e: (int(e.get("turn_index") or 0), str(e.get("kind") or ""), str(e.get("text") or "")))
    rows = list(by_scene.values())
    rows.sort(key=lambda r: (int(r.get("timeline_order") or 0), str(r.get("scene_id") or "")))
    return rows


def format_bool_cn(v: bool) -> str:
    return "是" if v else "否"


def write_experiences_md(
    path: Path,
    game: str,
    name: str,
    profile: dict,
    rows: List[dict],
) -> None:
    lines: List[str] = []
    lines.append(f"# {name} 的经历索引（{game}）")
    lines.append("")
    lines.append(f"- 英文名：{profile.get('name_en') or '—'}")
    lines.append(f"- 台词数：{profile.get('total_dialogue_turns', 0)}")
    lines.append(f"- 字数：{profile.get('total_chars', 0)}")
    lines.append(f"- 出现单元数：{profile.get('unit_count', 0)}")
    lines.append(f"- 出场小节数：{len(rows)}")
    lines.append(f"- 是否有个人剧情：{format_bool_cn(bool(profile.get('has_personal_story')))}")
    if profile.get("merged_aliases"):
        lines.append(f"- 已合并别名：{'、'.join(profile['merged_aliases'])}")
    if profile.get("mapping_note"):
        lines.append(f"- 映射说明：{profile['mapping_note']}")
    lines.append("")
    if not rows:
        lines.append("（未记录到出场小节。）")
    else:
        current_unit = None
        for ex in rows:
            if ex.get("unit_id") != current_unit:
                current_unit = ex.get("unit_id")
                lines.append(
                    f"## {ex.get('unit_title_raw') or current_unit}（{current_unit}，timeline={ex.get('timeline_order')}）"
                )
                lines.append("")
            lines.append(f"### {ex.get('section_title_raw') or '（无标题）'}（{ex.get('scene_id')}）")
            co = ex.get("co_speakers") or []
            lines.append(f"- 同场角色：{'、'.join(co) if co else '—'}")
            lines.append(f"- 本人台词数：{ex.get('turn_count_self', 0)}")
            excerpts = ex.get("excerpts") or []
            if excerpts:
                lines.append("- 摘录：")
                for e in excerpts:
                    label = "旁白" if e.get("kind") == "narration" else (e.get("speaker_norm") or e.get("kind"))
                    lines.append(f"  - [{label}] {e.get('text', '')}")
            lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def apply_character_dirs(
    game: str,
    data: Dict[str, Any],
    merges: List[dict],
    alias_to_canon: Dict[str, str],
    alias_reason: Dict[str, str],
    new_stats_list: List[dict],
    new_bm: Dict[str, Any],
) -> int:
    char_root = data["char_dir"]
    stats = {s["speaker_norm"]: s for s in new_stats_list}
    old_index = list(data["index"])
    by_name = {e["name_cn"]: e for e in old_index}
    removed_dirs: Set[str] = set()
    removed_names: Set[str] = set()
    dirs_to_remove: List[Path] = []
    updated_entries: Dict[str, dict] = {}

    for m in merges:
        canonical = m["canonical"]
        aliases = m["aliases"]
        if canonical not in by_name:
            raise SystemExit(f"{game}: canonical 角色索引不存在：{canonical}")
        canon_entry = dict(by_name[canonical])
        canon_dir = char_root / canon_entry["dir_name"]
        if not canon_dir.is_dir():
            raise SystemExit(f"{game}: canonical 角色目录不存在：{canon_dir}")

        prof_path = canon_dir / "profile_raw.json"
        canonical_prof = read_json(prof_path) if prof_path.exists() else {}
        old_merged = list(canonical_prof.get("merged_aliases") or [])
        merged_aliases = sorted(set(old_merged + aliases))

        speech_files: List[Path] = [canon_dir / "speeches.jsonl"]
        exp_files: List[Path] = [canon_dir / "experiences.jsonl"]
        extra_aliases_cn: Set[str] = set(canonical_prof.get("aliases_cn") or [])
        extra_aliases_en: List[str] = list(canonical_prof.get("aliases_en") or [])
        old_alias_profiles: List[dict] = []

        for alias in aliases:
            a_entry = by_name.get(alias)
            if a_entry is None:
                raise SystemExit(f"{game}: alias 角色索引不存在：{alias}")
            a_dir = char_root / a_entry["dir_name"]
            if a_dir.is_dir():
                a_prof_path = a_dir / "profile_raw.json"
                if a_prof_path.exists():
                    a_prof = read_json(a_prof_path)
                    old_alias_profiles.append(a_prof)
                    for x in a_prof.get("aliases_cn") or []:
                        extra_aliases_cn.add(x)
                    for x in a_prof.get("aliases_en") or []:
                        if x not in extra_aliases_en:
                            extra_aliases_en.append(x)
                speech_files.append(a_dir / "speeches.jsonl")
                exp_files.append(a_dir / "experiences.jsonl")
                dirs_to_remove.append(a_dir)
                removed_dirs.add(a_dir.name)
            else:
                # 幂等：已在先前执行中删除
                if alias not in old_merged:
                    raise SystemExit(
                        f"{game}: alias 目录缺失且不在 canonical.merged_aliases 中：{alias} ({a_dir})"
                    )
            removed_names.add(alias)

        st = stats.get(canonical, {})
        en_top = new_bm.get(canonical, {}).get("top_en") or canonical_prof.get("name_en")
        aliases_cn: Set[str] = set(extra_aliases_cn)
        aliases_cn.update(st.get("raw_aliases") or [])
        aliases_cn.update(aliases)
        aliases_cn.update(old_merged)
        for p in old_alias_profiles:
            aliases_cn.update(p.get("aliases_cn") or [])
        aliases_cn.add(canonical)

        aliases_en: List[str] = []
        if en_top:
            aliases_en.append(en_top)
        for x in (st.get("en_aliases") or []):
            if x and x not in aliases_en:
                aliases_en.append(x)
        for x in extra_aliases_en:
            if x and x not in aliases_en:
                aliases_en.append(x)
        for p in old_alias_profiles:
            for x in (p.get("aliases_en") or []):
                if x and x not in aliases_en:
                    aliases_en.append(x)
            if p.get("name_en") and p["name_en"] not in aliases_en:
                aliases_en.append(p["name_en"])

        personal_unit_ids = set(canonical_prof.get("personal_story_unit_ids") or [])
        has_personal = bool(canonical_prof.get("has_personal_story"))
        for p in old_alias_profiles:
            personal_unit_ids.update(p.get("personal_story_unit_ids") or [])
            has_personal = has_personal or bool(p.get("has_personal_story"))

        profile = dict(canonical_prof)
        profile.update({
            "safe_dir_name": canon_dir.name,
            "game": game,
            "name_cn": canonical,
            "name_en": en_top,
            "aliases_cn": sorted(aliases_cn),
            "aliases_en": aliases_en,
            "total_dialogue_turns": int(st.get("dialogue_turns", 0)),
            "total_chars": int(st.get("total_chars", 0)),
            "unit_count": int(st.get("unit_count", 0)),
            "units": list(st.get("units") or []),
            "top_interlocutors": list(st.get("top_interlocutors") or []),
            "has_personal_story": has_personal,
            "personal_story_unit_ids": sorted(personal_unit_ids),
            "merged_aliases": merged_aliases,
        })
        write_json(prof_path, profile)

        speeches = merge_speeches_files(speech_files, {a: alias_to_canon[a] for a in aliases if a in alias_to_canon})
        with (canon_dir / "speeches.jsonl").open("w", encoding="utf-8") as f:
            for rec in speeches:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        exps = merge_experiences_files(exp_files, {a: alias_to_canon[a] for a in aliases if a in alias_to_canon})
        with (canon_dir / "experiences.jsonl").open("w", encoding="utf-8") as f:
            for rec in exps:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        write_experiences_md(canon_dir / "experiences.md", game, canonical, profile, exps)

        # 所有 alias 文件读取并合并完成后再删除旧目录
        for d in dirs_to_remove:
            if d.exists():
                shutil.rmtree(d)
        dirs_to_remove.clear()

        # 更新 _index 条目
        canon_entry.update({
            "dir_name": canon_dir.name,
            "name_cn": canonical,
            "name_en": en_top,
            "dialogue_turns": int(st.get("dialogue_turns", 0)),
            "total_chars": int(st.get("total_chars", 0)),
            "unit_count": int(st.get("unit_count", 0)),
            "has_personal_story": has_personal,
            "forced_doll_profile": bool(canonical_prof.get("forced_doll_profile", canon_entry.get("forced_doll_profile", False))),
        })
        updated_entries[canonical] = canon_entry

    # 重建 _index.json
    new_index: List[dict] = []
    for e in old_index:
        n = e["name_cn"]
        if n in removed_names:
            continue
        if n in updated_entries:
            new_index.append(updated_entries[n])
        else:
            new_index.append(e)
    new_index.sort(key=lambda x: (-int(x.get("dialogue_turns") or 0), x["name_cn"]))
    write_json(char_root / "_index.json", new_index)

    # 更新 _unassigned_speakers.json（剔除被合并名字；若有映射则归一）
    un_path = char_root / "_unassigned_speakers.json"
    if un_path.exists():
        unassigned = read_json(un_path)
        seen_un: Set[str] = set()
        new_un: List[dict] = []
        for rec in unassigned:
            n = rec.get("speaker_norm")
            if n in alias_to_canon:
                # 通常 alias 是已建档角色，不会出现在 unassigned；保守移除
                continue
            if n in removed_names or n in seen_un:
                continue
            seen_un.add(n)
            new_un.append(rec)
        new_un.sort(key=lambda x: (-int(x.get("dialogue_turns") or 0), x.get("speaker_norm", "")))
        write_json(un_path, new_un)

    return len(removed_dirs)


def execute_game(game: str) -> dict:
    data = load_game_data(game)
    raw_map, merges = load_alias_map(game, data)
    alias_to_canon: Dict[str, str] = {}
    alias_reason: Dict[str, str] = {}
    for m in merges:
        for a in m["aliases"]:
            alias_to_canon[a] = m["canonical"]
            alias_reason[a] = m.get("reason", "")

    scenes_path = data["ir_dir"] / "scenes_cn.jsonl"
    audit_path = data["ir_dir"] / "merge_audit.json"
    existing_audit = read_json(audit_path) if audit_path.exists() else None

    # pre 快照（若已有审计文件则保留原始 pre）
    if existing_audit and isinstance(existing_audit.get("pre"), dict):
        pre_snapshot = existing_audit["pre"]
        prev_affected_total = int(existing_audit.get("affected_turns_total", 0) or 0)
        prev_affected_by_alias = dict(existing_audit.get("affected_by_alias", {}))
    else:
        pre_hash, pre_turns, pre_dial, pre_scenes = scene_speaker_raw_hash_and_turns(scenes_path)
        pre_snapshot = {
            "character_dirs": sum(1 for p in data["char_dir"].iterdir() if p.is_dir()),
            "index_entries": len(data["index"]),
            "scene_count": pre_scenes,
            "total_turns": pre_turns,
            "dialogue_turns": pre_dial,
            "speaker_raw_sha256": pre_hash,
        }
        prev_affected_total = 0
        prev_affected_by_alias = {}

    # 1) 更新 bilingual speaker map（先合并别名映射，再用于 stats）
    new_bm = merge_bilingual_map(data["bm"], merges, alias_to_canon)

    # 2) 更新 scenes_cn 并累计新统计
    stats_ctx, _, affected_now, affected_by_alias_now = apply_scenes_merge(
        game, scenes_path, alias_to_canon, alias_reason, data
    )
    new_stats_list = compute_speaker_stats(
        data,
        stats_ctx["speaker_turns"],
        stats_ctx["speaker_chars"],
        stats_ctx["speaker_units"],
        stats_ctx["speaker_raw_aliases"],
        stats_ctx["co_counter"],
        new_bm,
    )
    write_json(data["ir_dir"] / "bilingual_speaker_map.json", new_bm, sort_keys=True)
    write_json(data["ir_dir"] / "speaker_stats.json", new_stats_list)

    # 3) 合并角色目录与索引
    removed_count = apply_character_dirs(
        game, data, merges, alias_to_canon, alias_reason, new_stats_list, new_bm
    )

    # 4) 汇总新状态并写 audit
    new_index = read_json(data["char_dir"] / "_index.json")
    post_hash, post_turns, post_dial, post_scenes = scene_speaker_raw_hash_and_turns(scenes_path)
    if pre_snapshot.get("speaker_raw_sha256") != post_hash:
        raise SystemExit(
            f"{game}: 合并后 speaker_raw/text_raw 哈希发生变化，禁止继续！"
        )
    affected_by_alias = dict(prev_affected_by_alias)
    for a, c in affected_by_alias_now.items():
        affected_by_alias[a] = int(affected_by_alias.get(a, 0)) + int(c)
    affected_total = int(prev_affected_total) + int(affected_now)

    post_snapshot = {
        "character_dirs": sum(1 for p in data["char_dir"].iterdir() if p.is_dir()),
        "index_entries": len(new_index),
        "scene_count": post_scenes,
        "total_turns": post_turns,
        "dialogue_turns": post_dial,
        "speaker_raw_sha256": post_hash,
    }
    audit = {
        "game": game,
        "pre": pre_snapshot,
        "post": post_snapshot,
        "merges_count": len(merges),
        "aliases_count": sum(len(m["aliases"]) for m in merges),
        "affected_turns_this_run": affected_now,
        "affected_turns_total": affected_total,
        "affected_by_alias": dict(sorted(affected_by_alias.items())),
        "removed_dirs_this_run": removed_count,
    }
    write_json(audit_path, audit)
    log(
        "EXECUTE",
        f"{game}: 合并组 {len(merges)}，alias {audit['aliases_count']}，"
        f"本次影响 turn {affected_now}，角色目录 {pre_snapshot['character_dirs']} -> {post_snapshot['character_dirs']}，"
        f"speaker_raw 哈希一致",
    )
    return audit


# ---------------------------------------------------------------------------
# 阶段 C：校验
# ---------------------------------------------------------------------------

def verify_game(game: str) -> Tuple[int, List[str]]:
    data = load_game_data(game)
    raw_map, merges = load_alias_map(game, data, allow_applied=True)
    alias_to_canon: Dict[str, str] = {}
    for m in merges:
        for a in m["aliases"]:
            alias_to_canon[a] = m["canonical"]

    failures: List[str] = []
    passes: List[str] = []

    def ok(msg: str) -> None:
        passes.append(msg)
        print(f"[PASS] {game} {msg}")

    def fail(msg: str) -> None:
        failures.append(f"{game}: {msg}")
        print(f"[FAIL] {game} {msg}")

    char_root = data["char_dir"]
    ir_dir = data["ir_dir"]
    index = data["index"]
    by_name = data["by_name"]
    audit_path = ir_dir / "merge_audit.json"
    if not audit_path.exists():
        fail("缺少 merge_audit.json（请先运行 --execute）")
        return len(passes), failures
    audit = read_json(audit_path)
    pre = audit.get("pre", {})
    post = audit.get("post", {})

    # 1) 别名目录必须已删除、canonical 目录存在且含 merged_aliases
    dirs = {p.name for p in char_root.iterdir() if p.is_dir()}
    if len(dirs) != len(index):
        fail(f"角色目录数={len(dirs)} 与 _index 条目数={len(index)} 不一致")
    else:
        ok(f"角色目录数={len(dirs)} 与 _index 条目数一致")
    bad_alias_dirs = []
    for m in merges:
        c_entry = by_name.get(m["canonical"])
        if not c_entry:
            fail(f"canonical 不在索引：{m['canonical']}")
            continue
        c_dir = char_root / c_entry["dir_name"]
        if not c_dir.is_dir():
            fail(f"canonical 目录缺失：{c_entry['dir_name']}")
            continue
        prof_path = c_dir / "profile_raw.json"
        if not prof_path.exists():
            fail(f"canonical 缺少 profile_raw.json：{c_entry['dir_name']}")
            continue
        prof = read_json(prof_path)
        ma = set(prof.get("merged_aliases") or [])
        for a in m["aliases"]:
            if a not in ma:
                fail(f"{m['canonical']} profile.merged_aliases 缺少 {a}")
            a_entry = data["by_dir"].get(a) or by_name.get(a)
            # 通过旧名找目录：alias 可能已经不是索引条目，因此按安全目录名尝试
            safe_a = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", a).strip().strip(".")
            if safe_a in dirs or a in dirs:
                bad_alias_dirs.append(a)
        for fn in ("speeches.jsonl", "experiences.jsonl", "experiences.md"):
            fp = c_dir / fn
            if not fp.exists() or fp.stat().st_size == 0:
                fail(f"canonical 目录文件缺失/为空：{c_entry['dir_name']}/{fn}")
    if bad_alias_dirs:
        fail(f"被合并的 alias 目录仍存在：{bad_alias_dirs[:5]}")
    else:
        ok(f"全部 {sum(len(m['aliases']) for m in merges)} 个 alias 目录已删除，canonical merged_aliases 完整")

    # 2) 原始 speaker_raw 哈希零变动 + scenes 一致性
    scenes_path = ir_dir / "scenes_cn.jsonl"
    expected_hash = pre.get("speaker_raw_sha256")
    expected_total_turns = pre.get("total_turns")
    actual_hash, total_turns, dialogue_turns, scene_count = scene_speaker_raw_hash_and_turns(scenes_path)
    if expected_hash and actual_hash == expected_hash:
        ok(f"speaker_raw/text_raw 原始字段哈希零变动（pre==post=={actual_hash[:16]}…）")
    else:
        fail(f"speaker_raw/text_raw 哈希不一致：expected={expected_hash}, actual={actual_hash}")
    if expected_total_turns == total_turns:
        ok(f"总 turn 数未丢失：{total_turns}")
    else:
        fail(f"总 turn 数变化：pre={expected_total_turns}, post={total_turns}")

    # manifest 预期 turn 数
    manifest_turns = sum(int(m.get("turn_count_cn", 0) or 0) for m in data["manifest"])
    if manifest_turns == total_turns:
        ok(f"scenes_cn turn 总数与 manifest 一致：{total_turns}")
    else:
        fail(f"scenes_cn turn 总数={total_turns} != manifest {manifest_turns}")

    # 扫描 scenes，检查 speaker_norm/merged fields，并重算核心统计
    speaker_turns: Counter = Counter()
    speaker_chars: Counter = Counter()
    speaker_units: Dict[str, Set[str]] = defaultdict(set)
    speaker_raw_aliases: Dict[str, Set[str]] = defaultdict(set)
    co_counter: Dict[str, Counter] = defaultdict(Counter)
    eligible: Counter = Counter()
    merged_counts: Counter = Counter()
    bad_reason = 0
    alias_left = 0
    for sc in iter_jsonl(scenes_path):
        sid = sc.get("scene_id")
        sp_set: Set[str] = set()
        for t in sc.get("turns", []):
            sp = t.get("speaker_norm")
            if sp in alias_to_canon:
                alias_left += 1
            mf = t.get("speaker_merged_from")
            if mf is not None:
                froms = mf if isinstance(mf, list) else [mf]
                for orig in froms:
                    if orig not in alias_to_canon or alias_to_canon[orig] != sp:
                        bad_reason += 1
                    else:
                        merged_counts[orig] += 1
                if not t.get("speaker_merge_reason"):
                    bad_reason += 1
            if t.get("type") == "dialogue" and sp:
                speaker_turns[sp] += 1
                speaker_chars[sp] += len(t.get("text_raw") or "")
                speaker_units[sp].add(sc.get("unit_id"))
                if t.get("speaker_raw") is not None:
                    speaker_raw_aliases[sp].add(t["speaker_raw"])
                sp_set.add(sp)
                if not t.get("is_system_tip") and not t.get("is_missing_translation"):
                    eligible[sp] += 1
        sp_list = sorted(sp_set)
        for a in sp_list:
            for b in sp_list:
                if a != b:
                    co_counter[a][b] += 1

    if alias_left == 0:
        ok("scenes_cn 中无残留 alias 的 speaker_norm")
    else:
        fail(f"scenes_cn 仍存在 {alias_left} 条 alias speaker_norm")
    if bad_reason == 0:
        ok("speaker_merged_from / speaker_merge_reason 字段与别名映射一致")
    else:
        fail(f"speaker_merged_from / speaker_merge_reason 异常 {bad_reason} 条")
    expected_aff = audit.get("affected_by_alias", {})
    mismatched_aff = []
    for a in alias_to_canon:
        exp = int(expected_aff.get(a, 0))
        act = int(merged_counts.get(a, 0))
        if exp != act:
            mismatched_aff.append((a, exp, act))
    if not mismatched_aff:
        ok(f"受影响 turn 数逐别名核对一致（共 {sum(merged_counts.values())} 条）")
    else:
        fail(f"受影响 turn 数不一致：{mismatched_aff[:5]}")

    # 3) speaker_stats 与 bilingual map
    stats_list = read_json(ir_dir / "speaker_stats.json")
    stats = {s["speaker_norm"]: s for s in stats_list}
    if len(stats) != len(stats_list):
        fail("speaker_stats 存在重复 speaker_norm")
    else:
        ok(f"speaker_stats 条目唯一：{len(stats_list)}")
    if any(k in stats for k in alias_to_canon):
        fail("speaker_stats 仍包含 alias 条目")
    else:
        ok("speaker_stats 已合并全部 alias")
    bm = read_json(ir_dir / "bilingual_speaker_map.json")
    if any(k in bm for k in alias_to_canon):
        fail("bilingual_speaker_map 仍包含 alias 条目")
    else:
        ok("bilingual_speaker_map 已合并全部 alias")
    expected_stats = compute_speaker_stats(
        data, speaker_turns, speaker_chars, speaker_units, speaker_raw_aliases, co_counter, bm
    )
    if expected_stats == stats_list:
        ok("speaker_stats 与 scenes_cn 重算结果完全一致（含共现/别名统计）")
    else:
        # 精确指出差异
        diffs = []
        es = {x["speaker_norm"]: x for x in expected_stats}
        for k in sorted(set(es) | set(stats)):
            if es.get(k) != stats.get(k):
                diffs.append(k)
        fail(f"speaker_stats 与 scenes_cn 重算结果不一致，示例={diffs[:5]}")
    # 顺序校验
    sorted_stats = sorted(stats_list, key=lambda x: (-x["dialogue_turns"], -x["total_chars"], x["speaker_norm"]))
    if sorted_stats == stats_list:
        ok("speaker_stats 排序规范")
    else:
        fail("speaker_stats 未按规范排序")

    # 4) 角色目录完整性 / speeches experiences 去重排序
    bad_dirs = []
    bad_speech = 0
    bad_exp = 0
    checked_dirs = 0
    for e in index:
        d = char_root / e["dir_name"]
        if not d.is_dir():
            bad_dirs.append((e["dir_name"], "missing dir"))
            continue
        for fn in ("profile_raw.json", "speeches.jsonl", "experiences.jsonl", "experiences.md"):
            fp = d / fn
            if not fp.exists() or fp.stat().st_size == 0:
                bad_dirs.append((e["dir_name"], "missing/empty " + fn))
        try:
            prof = read_json(d / "profile_raw.json")
        except Exception as ex:
            bad_dirs.append((e["dir_name"], f"profile JSON: {ex}"))
            continue
        if prof.get("name_cn") != e["name_cn"] or prof.get("safe_dir_name") != e["dir_name"]:
            bad_dirs.append((e["dir_name"], "profile name_cn/safe_dir_name mismatch"))
        st = stats.get(e["name_cn"], {})
        if prof.get("total_dialogue_turns") != st.get("dialogue_turns", e.get("dialogue_turns")):
            bad_dirs.append((e["dir_name"], "profile turns != stats"))
        if int(e.get("dialogue_turns", 0)) != int(st.get("dialogue_turns", 0)):
            bad_dirs.append((e["dir_name"], "_index turns != stats"))
        # speeches 去重/排序/数量
        sp_rows = list(iter_jsonl(d / "speeches.jsonl"))
        keys = [(r.get("scene_id"), r.get("turn_index"), r.get("utterance_raw"), r.get("utterance_norm")) for r in sp_rows]
        if len(keys) != len(set(keys)):
            bad_speech += 1
        order_keys = [(int(r.get("timeline_order") or 0), str(r.get("scene_id") or ""), int(r.get("turn_index") or 0), str(r.get("utterance_raw") or "")) for r in sp_rows]
        if order_keys != sorted(order_keys):
            bad_speech += 1
        if len(sp_rows) != int(eligible.get(e["name_cn"], 0)):
            bad_speech += 1
        # experiences 去重/排序
        exp_rows = list(iter_jsonl(d / "experiences.jsonl"))
        sids = [r.get("scene_id") for r in exp_rows]
        if len(sids) != len(set(sids)):
            bad_exp += 1
        exp_order = [(int(r.get("timeline_order") or 0), str(r.get("scene_id") or "")) for r in exp_rows]
        if exp_order != sorted(exp_order):
            bad_exp += 1
        checked_dirs += 1
    if bad_dirs:
        fail(f"角色目录/索引异常：{bad_dirs[:5]}")
    else:
        ok(f"全部 {checked_dirs} 个角色目录结构、索引与统计字段一致")
    if bad_speech == 0:
        ok("全部 characters/speeches.jsonl 去重、排序与 scenes 可发言 turn 数一致")
    else:
        fail(f"speeches.jsonl 异常计数={bad_speech}")
    if bad_exp == 0:
        ok("全部 characters/experiences.jsonl 无重复 scene 且按时间线排序")
    else:
        fail(f"experiences.jsonl 异常计数={bad_exp}")

    # 5) gfl2 g2-doll 69/69 完整性
    if game == "gfl2":
        forced = [e for e in index if e.get("forced_doll_profile")]
        if len(forced) != 69:
            fail(f"gfl2 forced_doll_profile 条目数={len(forced)}，期望 69")
        else:
            ok("gfl2 受保护 g2-doll 角色索引 69/69 全部保留")
        doll_expected = sorted(
            p.name for p in (CORPUS_DIR / "gfl2").iterdir()
            if p.is_dir() and p.name.startswith("g2-doll-")
        )
        covered: Set[str] = set()
        for e in index:
            prof = profile_for(data, e["name_cn"])
            if prof.get("doll_unit_id"):
                covered.add(prof["doll_unit_id"])
            for uid in prof.get("personal_story_unit_ids") or []:
                if uid.startswith("g2-doll-"):
                    covered.add(uid)
        missing = [d for d in doll_expected if d not in covered]
        if len(doll_expected) != 69:
            fail(f"原始语料 g2-doll-* 目录数={len(doll_expected)}，期望 69")
        elif missing:
            fail(f"g2-doll-* 未覆盖：{missing[:5]}")
        else:
            ok("原始语料 69 个 g2-doll-* 目录全部 69/69 建档覆盖")
        # 关键独立变体必须同时存在
        for pair in (("寇尔芙", "寇尔芙·镜刻"), ("纳美西丝", "纳美西丝·衍光")):
            if all(n in by_name for n in pair):
                ok(f"独立变体保留：{pair[0]} / {pair[1]}")
            else:
                fail(f"独立变体丢失：{pair}")

    # 6) 审计字段一致性
    if post.get("speaker_raw_sha256") == actual_hash and post.get("total_turns") == total_turns:
        ok("merge_audit post 快照与当前状态一致")
    else:
        fail("merge_audit post 快照与当前状态不一致")

    return len(passes), failures


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_discover(games: Tuple[str, ...]) -> int:
    for g in games:
        discover_game(g)
    return 0


def cmd_execute(games: Tuple[str, ...]) -> int:
    for g in games:
        execute_game(g)
    return 0


def cmd_verify(games: Tuple[str, ...]) -> int:
    total_pass = 0
    all_fail: List[str] = []
    for g in games:
        p, f = verify_game(g)
        total_pass += p
        all_fail.extend(f)
    print("\n=== merge_characters.py --verify 结论 ===")
    if all_fail:
        print(f"FAIL：失败 {len(all_fail)} 项")
        for f in all_fail:
            print("  -", f)
        return 1
    print(f"ALL PASS：共 {total_pass} 项检查全部通过。")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="角色别名 AI 审核合并工具（GFL1/GFL2）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--discover", action="store_true", help="发现候选并写入 alias_candidates.json")
    mode.add_argument("--execute", action="store_true", help="应用 character_alias_map.json 并刷新 IR/角色目录")
    mode.add_argument("--verify", action="store_true", help="严格校验合并结果")
    parser.add_argument("--game", choices=("gfl1", "gfl2", "all"), default="all")
    args = parser.parse_args(argv)
    games = GAMES if args.game == "all" else (args.game,)
    if args.discover:
        return cmd_discover(games)
    if args.execute:
        return cmd_execute(games)
    if args.verify:
        return cmd_verify(games)
    return 0


if __name__ == "__main__":
    sys.exit(main())
