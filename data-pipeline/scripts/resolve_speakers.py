#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上下文推测未确定角色发言并刷新 IR / 审计日志 / 角色目录。

用法：
  python3 scripts/resolve_speakers.py --execute
  python3 scripts/resolve_speakers.py --verify
  python3 scripts/resolve_speakers.py --dry-run   # 可选：只预览规则统计，不落盘

约束：
  - 原始语料目录只读，绝不修改任何原始 TXT。
  - speaker_raw 原样保留；仅在目标 turn 上写入
    speaker_resolved / speaker_resolution_confidence / speaker_resolution_evidence。
  - 仅用 Python 3 标准库。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
CORPUS = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"
DATA_DIR = WORKSPACE / "data"
IR_DIR = DATA_DIR / "ir"
CHAR_DIR = DATA_DIR / "characters"
RAW_MANIFEST_PATH = IR_DIR / "raw_manifest_sha256.json"

GAMES = ("gfl1", "gfl2")
VALID_CONF = ("high", "medium", "unknown")
RULE_NAMES = (
    "suffix_strip",
    "self_intro_or_next_turn_reveal",
    "vocative_address",
    "narration_attribution",
    "personal_story_titular",
    "fallback_unknown",
)

PURE_RE = re.compile(r"^[？?]+$")
PURE_EXACT = {
    "未知对象", "未知声音", "神秘人", "神秘声音", "神秘少女", "神秘男子",
}
DO_NOT_TOUCH_EXACT = {
    "系统", "广播", "提示", "路人", "店员", "军方士兵", "军官",
    "治安队长", "治安部长", "曼尼安保士兵", "工作人员", "主持人",
    "老板", "警卫", "通讯", "武装人员", "话题", "旁白", "人类男子",
}
DO_NOT_TOUCH_KEYWORDS = (
    "系统", "广播", "旁白", "话题", "提示", "工作人员", "主持人",
    "老板", "警卫", "路人", "店员", "军方士兵", "军官", "治安队长",
    "治安部长", "曼尼安保士兵", "武装人员", "人类男子",
)
DESCRIPTIVE_KEYWORDS = ("声音", "女声", "男声", "少女")
PRONOUN_LABELS = {
    "我", "你", "您", "他", "她", "它", "我们", "你们", "他们", "她们",
    "它们", "大家", "众人", "自己", "“我”", "“你”", "“他”", "“她”",
    "“我们”", "“你们”", "“他们”", "“她们”",
}
CLUSTER_GAP = 5  # 同一标签出现间隔超过 5 个 turn 时视作独立上下文簇

# 角色建档准入过滤（与 parse_corpus.py 保持一致）
GENERIC_LABEL_KEYWORDS = (
    "未知", "系统", "广播", "通讯", "管理员", "提示", "旁白", "话题",
    "士兵", "路人", "群众", "市民", "难民", "村民", "人群", "大众",
    "所有人", "大家", "某人", "声音", "机械", "兵蚁", "守卫", "卫兵",
    "女声", "男声", "老人", "少年", "少女", "男子", "女子", "男人",
    "女人", "孩子", "儿童", "工作人员", "研究员", "店员", "老板",
    "客人", "顾客", "司机", "警卫", "保安", "军官", "播报", "新闻",
    "狙击兵", "冲锋兵", "战斗者", "防卫兵", "逃脱者", "维稳", "治安",
    "众人", "人形", "人类", "男性", "女性", "乘客", "居民", "医护",
    "武装人员", "武装者", "突击队员", "接线员", "服务员", "侍者",
    "主持人", "裁判", "播报员", "学生", "居民", "医护",
)
GENERIC_EXACT_LABELS = {
    "Tip", "Tips", "TipEX", "Tips1", "提示", "旁白", "话题", "系统",
    "系统提示", "众人", "人形", "人形们", "乘客", "厨师", "员工",
    "服务员", "侍者", "接线员", "审讯员", "船长", "监狱长",
}

VOC_BEFORE = set("，,、：:；;！!？?…—-\n\t （(“\"'「『【[《<")
VOC_AFTER = set("，,、：:；;！!？?…。.\n）)”\"'」』】]》>")
ACTION_RE = re.compile(
    r"(?:说道|说|问道|问|喊道|喊|叫住|叫|答道|回答|答|低语|嘟囔|开口|发声|"
    r"敲门|敲了敲|走进|走了进来|走进来|出现|现身|联系|通讯|来电|接通|通话|"
    r"响起|呼唤|聊天|交谈|谈话)"
)
NEG_BEFORE_RE = re.compile(r"(?:并没有|没有|并未|不再|无法|难以|不曾|未曾|没|未|不|别)")
SELF_INTRO_RE = re.compile(r"(?:我叫|我是)")

SEP = "=" * 60


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def log(status: str, msg: str) -> None:
    print(f"[{status}] {msg}", flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def natural_key(s: str) -> Tuple[Any, ...]:
    parts = re.split(r"(\d+)", s)
    out: List[Any] = []
    for p in parts:
        out.append(int(p) if p.isdigit() else p)
    return tuple(out)


def load_manifest(path: Path) -> List[Dict[str, Any]]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_known_chars(game: str, manifest: List[Dict[str, Any]]) -> Set[str]:
    idx_path = CHAR_DIR / game / "_index.json"
    with idx_path.open("r", encoding="utf-8") as f:
        idx = json.load(f)
    raw_names: Set[str] = {
        x["name_cn"] for x in idx
        if x.get("name_cn") and x["name_cn"] not in PRONOUN_LABELS
    }
    for m in manifest:
        if m.get("category") == "doll" and m.get("title_cn") and m["title_cn"] not in PRONOUN_LABELS:
            raw_names.add(m["title_cn"])
    known = set(raw_names)
    # 过滤“<KnownChar>？”/“<KnownChar>的声音”等在历史角色索引中残留的变体条目，
    # 统一回到规范具名角色，避免 vocative 规则命中“G36？”这种带后缀的已知名。
    for n in list(known):
        if n in PRONOUN_LABELS:
            known.discard(n)
            continue
        base, removed = strip_label_suffix_raw(n)
        if removed and base and base != n and base in raw_names:
            known.discard(n)
    return known


def build_known_regex(known: Set[str]) -> re.Pattern:
    names = sorted((n for n in known if n), key=lambda x: (-len(x), x))
    body = "|".join(re.escape(n) for n in names)
    return re.compile(r"(?<![A-Za-z0-9_])(?:" + body + r")(?![A-Za-z0-9_])")


def is_cjk(ch: str) -> bool:
    return bool(ch) and ("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")


# ---------------------------------------------------------------------------
# 目标标签与规则实现
# ---------------------------------------------------------------------------

def is_do_not_touch(name: str) -> bool:
    if name in DO_NOT_TOUCH_EXACT:
        return True
    if any(k in name for k in DO_NOT_TOUCH_KEYWORDS):
        return True
    return False


def is_pure_placeholder(label: Optional[str]) -> bool:
    if not label:
        return False
    return bool(PURE_RE.fullmatch(label)) or label in PURE_EXACT


def strip_label_suffix_raw(label: str) -> Tuple[str, str]:
    cur = label
    removed: List[str] = []
    changed = True
    while changed and cur:
        changed = False
        for suf in ("的声音", "（通讯）", "(通讯)"):
            if len(cur) > len(suf) and cur.endswith(suf):
                removed.append(suf)
                cur = cur[: -len(suf)]
                changed = True
                break
        if changed:
            continue
        m = re.match(r"^(.*?)[？?]+$", cur)
        if m and m.group(1):
            removed.append(cur[len(m.group(1)):])
            cur = m.group(1)
            changed = True
    return cur.strip(), "".join(removed)


def suffix_strip_candidate(label: str, known: Set[str]) -> Optional[Tuple[str, str]]:
    cur, removed = strip_label_suffix_raw(label)
    if removed and cur and cur in known:
        return cur, removed
    return None


def is_target_label(label: Optional[str], known: Set[str]) -> bool:
    if not label:
        return False
    if is_do_not_touch(label):
        return False
    if is_pure_placeholder(label):
        return True
    if suffix_strip_candidate(label, known) is not None:
        return True
    if any(k in label for k in DESCRIPTIVE_KEYWORDS):
        return True
    return False


def baseline_label(turn: Dict[str, Any]) -> Optional[str]:
    """幂等基线：已被处理过的目标 turn 还原为原始 speaker_raw 作为上下文标签。"""
    if turn.get("speaker_resolution_confidence") is not None and turn.get("speaker_raw"):
        return turn["speaker_raw"]
    return turn.get("speaker_norm")


def rule_suffix(label: str, known: Set[str]) -> Tuple[str, Optional[str], Optional[str]]:
    cand = suffix_strip_candidate(label, known)
    if not cand:
        return "none", None, None
    base, removed = cand
    return (
        "candidate",
        base,
        f"suffix_strip: 剥离后缀“{removed or '同名'}”后得到已知角色“{base}”",
    )


def find_self_intro(text: str, known_sorted: List[str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for m in SELF_INTRO_RE.finditer(text):
        rest = text[m.end(): m.end() + 40]
        rest_l = rest.lstrip(" \t“\"'「『（(")
        for name in known_sorted:
            if rest_l.startswith(name):
                raw_snip = text[max(0, m.start() - 6): m.end() + len(rest_l[:len(name)]) + 8]
                found.append((name, raw_snip.replace("\n", " ")))
                break
    return found


def rule_self_intro_or_reveal(
    turns: List[Dict[str, Any]],
    baseline: List[Optional[str]],
    group_positions: List[int],
    label: str,
    known: Set[str],
    known_sorted: List[str],
    allow_reveal: bool = True,
) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    # A. 自我介绍
    intro_candidates: Dict[str, Tuple[int, str]] = {}
    for pos in group_positions:
        t = turns[pos]
        text = t.get("text_raw") or t.get("text_norm") or ""
        for name, snip in find_self_intro(text, known_sorted):
            if name not in intro_candidates:
                intro_candidates[name] = (t.get("turn_index", pos), snip)
    if len(intro_candidates) == 1:
        name, (ti, snip) = next(iter(intro_candidates.items()))
        return (
            "candidate",
            name,
            "high",
            f"self_intro_or_next_turn_reveal: turn {ti} 自我介绍“{snip[:48]}”指向已知角色“{name}”",
        )
    if len(intro_candidates) > 1:
        detail = "、".join(sorted(intro_candidates.keys()))
        return (
            "conflict",
            None,
            None,
            f"self_intro_or_next_turn_reveal: 自我介绍出现多个候选：{detail}",
        )

    if not allow_reveal:
        return "none", None, None, None

    # B. VN 经典揭晓：目标标签停止出现后的 1-3 条台词内首次出现新已知角色。
    # 保守约束：目标标签的发言应为连续对话块（中间允许旁白/系统提示，不与其他说话人交错），
    # 且揭晓前不得先插入本小节已发言过的已知角色，避免把场景切换误判为身份揭晓。
    first_pos, last_pos = min(group_positions), max(group_positions)
    own_text = "\n".join((turns[p].get("text_raw") or "") for p in group_positions)
    for p in range(first_pos, last_pos + 1):
        t = turns[p]
        if t.get("type") == "dialogue" and baseline[p] != label:
            return "none", None, None, None

    seen: Set[str] = set()
    for p in range(last_pos + 1):
        t = turns[p]
        if t.get("type") == "dialogue":
            sp = baseline[p]
            if sp in known:
                seen.add(sp)
    candidates: Dict[str, int] = {}
    dialogue_count = 0
    p = last_pos + 1
    first_candidate_seen = False
    while p < len(turns) and dialogue_count < 3:
        t = turns[p]
        if t.get("type") == "dialogue":
            dialogue_count += 1
            sp = baseline[p]
            if sp in known:
                if sp in seen:
                    if not first_candidate_seen:
                        # 揭示前先出现本小节已登场的已知角色：不是经典“未知标签→新角色”揭晓
                        return "none", None, None, None
                else:
                    # 目标标签自己的台词里已出现该新角色名，通常是在呼唤/谈论对方，
                    # 不是“未知标签本人被揭晓为该角色”。
                    if sp in own_text:
                        return "none", None, None, None
                    candidates.setdefault(sp, p)
                    first_candidate_seen = True
                    seen.add(sp)
            elif not first_candidate_seen and sp and sp != label and not is_pure_placeholder(sp):
                # 中间插入其他明确标签而非旁白，降低误判
                return "none", None, None, None
        p += 1
    if len(candidates) == 1:
        name, first_pos = next(iter(candidates.items()))
        last_ti = turns[last_pos].get("turn_index", last_pos)
        first_ti = turns[first_pos].get("turn_index", first_pos)
        return (
            "candidate",
            name,
            "high",
            f"self_intro_or_next_turn_reveal: 标签“{label}”最后出现于 turn {last_ti}，"
            f"随后 {dialogue_count} 条台词内首次登场已知角色“{name}”（turn {first_ti}）",
        )
    if len(candidates) > 1:
        detail = "、".join(sorted(candidates.keys()))
        return (
            "conflict",
            None,
            None,
            f"self_intro_or_next_turn_reveal: 停止出现后的 1-3 条台词内出现多个候选：{detail}",
        )
    return "none", None, None, None


def find_vocatives(text: str, known_regex: re.Pattern, known: Set[str]) -> List[Tuple[str, int, int, str]]:
    out: List[Tuple[str, int, int, str]] = []
    open_quotes = set("“\"「『'")
    close_quotes = set("”\"」』'")
    for m in known_regex.finditer(text):
        name = m.group(0)
        if name not in known:
            continue
        start, end = m.span()
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        if start > 0 and before not in VOC_BEFORE:
            continue
        if end < len(text) and after not in VOC_AFTER:
            continue
        # 引号内提及通常不是称呼（如“秘书”被调回）
        if before in open_quotes and after in close_quotes:
            continue
        snip = text[max(0, start - 12): min(len(text), end + 12)].replace("\n", " ")
        out.append((name, start, end, snip))
    return out


def rule_vocative(
    turns: List[Dict[str, Any]],
    baseline: List[Optional[str]],
    group_positions: List[int],
    label: str,
    known: Set[str],
    known_regex: re.Pattern,
) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    candidates: Dict[str, Tuple[int, int, str, str]] = {}
    own_text = "\n".join((turns[p].get("text_raw") or "") for p in group_positions)
    n = len(turns)
    for pos in group_positions:
        for q in range(max(0, pos - 2), min(n, pos + 3)):
            if q == pos:
                continue
            tq = turns[q]
            if tq.get("type") != "dialogue" or tq.get("is_system_tip") or tq.get("is_missing_translation"):
                continue
            other = baseline[q]
            if not other or other == label:
                continue
            text = tq.get("text_raw") or tq.get("text_norm") or ""
            for name, v_s, v_e, snip in find_vocatives(text, known_regex, known):
                if name == other or name == label:
                    continue
                # 目标标签自己的台词里已提到该名字，通常是在称呼/谈论对方而非其本人
                if name in own_text:
                    continue
                # 过滤只由“指挥官！”之类独立感叹构成、极易误指向第三人的称呼
                if name == "指挥官":
                    stripped = text[v_s:v_e]
                    remainder = (text[:v_s] + text[v_e:]).strip(" \t\n\r，,、：:；;！!？?…—-“”「」『』（）()\"'")
                    if not remainder and len(stripped) <= 5:
                        continue
                dist = abs(q - pos)
                prev = candidates.get(name)
                if prev is None or dist < prev[0]:
                    candidates[name] = (
                        dist,
                        tq.get("turn_index", q),
                        other,
                        snip,
                    )
    if len(candidates) == 1:
        name, (dist, ti, other, snip) = next(iter(candidates.items()))
        conf = "high" if dist <= 1 else "medium"
        return (
            "candidate",
            name,
            conf,
            f"vocative_address: ±{dist} 轮内其他说话人“{other}”在 turn {ti} "
            f"的发言“{snip[:48]}”中呼唤已知角色“{name}”",
        )
    if len(candidates) > 1:
        detail = "、".join(sorted(candidates.keys()))
        return (
            "conflict",
            None,
            None,
            f"vocative_address: 相邻对话出现多个候选称呼：{detail}",
        )
    return "none", None, None, None


def sentence_around(text: str, start: int, end: int) -> str:
    stops = "。！？!?\n"
    lo = 0
    best = -1
    for ch in stops:
        idx = text.rfind(ch, 0, start)
        if idx > best:
            best = idx
    if best >= 0:
        lo = best + 1
    hi = len(text)
    for ch in stops:
        idx = text.find(ch, end)
        if idx >= 0 and idx < hi:
            hi = idx + 1
    return text[lo:hi].strip()


def rule_narration(
    turns: List[Dict[str, Any]],
    group_positions: List[int],
    known: Set[str],
    known_regex: re.Pattern,
) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    candidates: Dict[str, Tuple[int, str]] = {}
    own_text = "\n".join((turns[p].get("text_raw") or "") for p in group_positions)
    n = len(turns)
    for pos in group_positions:
        for q in range(max(0, pos - 1), min(n, pos + 2)):
            tq = turns[q]
            if tq.get("type") != "narration":
                continue
            text = tq.get("text_raw") or tq.get("text_norm") or ""
            if not text:
                continue
            for m in known_regex.finditer(text):
                name = m.group(0)
                if name not in known or name in own_text:
                    continue
                start, end = m.span()
                # 单字中文名避免误命中常见词内部
                if len(name) == 1 and is_cjk(name):
                    before = text[start - 1] if start > 0 else ""
                    after = text[end] if end < len(text) else ""
                    if is_cjk(before) or is_cjk(after):
                        continue
                sent = sentence_around(text, start, end)
                # 名称在旁白句中的相对位置映射回原句
                sent_offset = text.find(sent) if sent else -1
                if sent_offset < 0:
                    sent_offset = 0
                rel_s = start - sent_offset
                rel_e = end - sent_offset
                action_ok = False
                for am in ACTION_RE.finditer(sent):
                    # 检查动作是否被否定，如“没有回答”“沉默未开口”
                    prefix = sent[max(0, am.start() - 6): am.start()]
                    if NEG_BEFORE_RE.search(prefix):
                        continue
                    # 动作词与角色名距离过远时不计
                    if am.end() < rel_s:
                        dist = rel_s - am.end()
                    elif am.start() > rel_e:
                        dist = am.start() - rel_e
                    else:
                        dist = 0
                    if dist <= 18:
                        action_ok = True
                        break
                if not action_ok:
                    continue
                candidates.setdefault(name, (tq.get("turn_index", q), sent))
    if len(candidates) == 1:
        name, (ti, sent) = next(iter(candidates.items()))
        return (
            "candidate",
            name,
            "medium",
            f"narration_attribution: 邻接旁白 turn {ti}“{sent[:60]}”提及已知角色“{name}”正在说话/发声/出现/联系",
        )
    if len(candidates) > 1:
        detail = "、".join(sorted(candidates.keys()))
        return (
            "conflict",
            None,
            None,
            f"narration_attribution: 邻接旁白出现多个候选角色：{detail}",
        )
    return "none", None, None, None


def rule_personal_story(
    game: str,
    scene: Dict[str, Any],
    turns: List[Dict[str, Any]],
    baseline: List[Optional[str]],
    target_labels: Set[str],
    known: Set[str],
    doll_unit_scenes: Dict[str, List[Tuple[int, Set[str]]]],
) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    if game != "gfl2":
        return "none", None, None, None
    unit_id = scene.get("unit_id") or ""
    if not unit_id.startswith("g2-doll-"):
        return "none", None, None, None
    doll_name = scene.get("unit_title_raw") or ""
    if not doll_name or doll_name not in known:
        return "none", None, None, None
    scene_speakers: Set[str] = set()
    for pos, t in enumerate(turns):
        if t.get("type") == "dialogue" and baseline[pos]:
            scene_speakers.add(baseline[pos])  # type: ignore[arg-type]
    non_target = scene_speakers - target_labels
    if "指挥官" not in scene_speakers or not non_target.issubset({"指挥官"}):
        return "none", None, None, None
    sec_idx = int(scene.get("section_index") or 0)
    scene_text = "\n".join((t.get("text_raw") or "") for t in turns)
    appeared = doll_name in scene_text
    if not appeared:
        for sec, sp_set in doll_unit_scenes.get(unit_id, []):
            if sec >= sec_idx and doll_name in sp_set:
                appeared = True
                break
    if not appeared:
        return "none", None, None, None
    return (
        "candidate",
        doll_name,
        "medium",
        f"personal_story_titular: 单元 {unit_id} 小节 {sec_idx} 仅含“指挥官”与未知标签，"
        f"且单元主角“{doll_name}”在同小节/后续小节明确登场",
    )


def resolve_group(
    game: str,
    scene: Dict[str, Any],
    turns: List[Dict[str, Any]],
    baseline: List[Optional[str]],
    label: str,
    group_positions: List[int],
    known: Set[str],
    known_sorted: List[str],
    known_regex: re.Pattern,
    target_labels: Set[str],
    doll_unit_scenes: Dict[str, List[Tuple[int, Set[str]]]],
    allow_reveal: bool = True,
) -> Tuple[str, str, str, str]:
    """返回 (resolved, confidence, rule, evidence_without_rule_prefix？)"""
    # 1. suffix_strip
    st, cand, ev = rule_suffix(label, known)
    if st == "candidate":
        assert cand is not None and ev is not None
        return cand, "high", "suffix_strip", ev.split(": ", 1)[1]

    # 2. self_intro_or_next_turn_reveal
    st, cand, conf, ev = rule_self_intro_or_reveal(
        turns, baseline, group_positions, label, known, known_sorted, allow_reveal=allow_reveal
    )
    if st == "candidate":
        assert cand is not None and conf is not None and ev is not None
        return cand, conf, "self_intro_or_next_turn_reveal", ev.split(": ", 1)[1]
    if st == "conflict":
        return "未知", "unknown", "fallback_unknown", ev or "候选冲突"

    # 3. vocative_address
    st, cand, conf, ev = rule_vocative(
        turns, baseline, group_positions, label, known, known_regex
    )
    if st == "candidate":
        assert cand is not None and conf is not None and ev is not None
        return cand, conf, "vocative_address", ev.split(": ", 1)[1]
    if st == "conflict":
        return "未知", "unknown", "fallback_unknown", ev or "候选冲突"

    # 4. narration_attribution
    st, cand, conf, ev = rule_narration(
        turns, group_positions, known, known_regex
    )
    if st == "candidate":
        assert cand is not None and conf is not None and ev is not None
        return cand, conf, "narration_attribution", ev.split(": ", 1)[1]
    if st == "conflict":
        return "未知", "unknown", "fallback_unknown", ev or "候选冲突"

    # 5. personal_story_titular
    st, cand, conf, ev = rule_personal_story(
        game, scene, turns, baseline, target_labels, known, doll_unit_scenes
    )
    if st == "candidate":
        assert cand is not None and conf is not None and ev is not None
        return cand, conf, "personal_story_titular", ev.split(": ", 1)[1]
    if st == "conflict":
        return "未知", "unknown", "fallback_unknown", ev or "候选冲突"

    # 6. fallback_unknown
    return "未知", "unknown", "fallback_unknown", "未命中任何确定性规则"


# ---------------------------------------------------------------------------
# 扫描 / 应用
# ---------------------------------------------------------------------------

def build_doll_scene_map(game: str, scenes_path: Path) -> Dict[str, List[Tuple[int, Set[str]]]]:
    out: Dict[str, List[Tuple[int, Set[str]]]] = defaultdict(list)
    if game != "gfl2":
        return out
    with scenes_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            sc = json.loads(line)
            uid = sc.get("unit_id") or ""
            if not uid.startswith("g2-doll-"):
                continue
            sp = set()
            for t in sc.get("turns") or []:
                if t.get("type") == "dialogue":
                    b = baseline_label(t)
                    if b:
                        sp.add(b)
            out[uid].append((int(sc.get("section_index") or 0), sp))
    return out


def compute_speaker_stats(game: str, scenes: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    bilingual_path = IR_DIR / game / "bilingual_speaker_map.json"
    with bilingual_path.open("r", encoding="utf-8") as f:
        bilingual_map = json.load(f)

    speaker_turns: Counter = Counter()
    speaker_valid_turns: Counter = Counter()
    speaker_chars: Counter = Counter()
    speaker_units: Dict[str, Set[str]] = defaultdict(set)
    speaker_raw_aliases: Dict[str, Set[str]] = defaultdict(set)
    speaker_en: Dict[str, str] = {}

    # 预先读取一遍场景做统计（scenes 为可迭代，调用方传列表或重开流）
    scene_list = list(scenes)
    for sc in scene_list:
        for t in sc.get("turns") or []:
            if t.get("type") != "dialogue":
                continue
            sp = t.get("speaker_norm")
            if not sp:
                continue
            speaker_turns[sp] += 1
            speaker_chars[sp] += len(t.get("text_raw") or "")
            speaker_units[sp].add(sc.get("unit_id") or "")
            if not t.get("is_missing_translation") and not t.get("is_system_tip"):
                speaker_valid_turns[sp] += 1
            raw = t.get("speaker_raw")
            if raw is not None:
                speaker_raw_aliases[sp].add(raw)

    co_counter: Dict[str, Counter] = defaultdict(Counter)
    for sc in scene_list:
        sp_set = {
            t.get("speaker_norm")
            for t in (sc.get("turns") or [])
            if t.get("type") == "dialogue" and t.get("speaker_norm")
        }
        sp_list = sorted(sp_set)  # type: ignore[arg-type]
        for a in sp_list:
            for b in sp_list:
                if a != b:
                    co_counter[a][b] += 1

    # unit timeline order from manifest
    manifest_path = IR_DIR / game / "manifest.json"
    unit_order: Dict[str, int] = {}
    if manifest_path.exists():
        for m in load_manifest(manifest_path):
            unit_order[m.get("unit_id", "")] = int(m.get("timeline_order") or 0)

    stats: List[Dict[str, Any]] = []
    for sp, turns_n in speaker_turns.items():
        units_sorted = sorted(speaker_units[sp], key=lambda u: (unit_order.get(u, 0), u))
        en_candidates = bilingual_map.get(sp, {}).get("candidates", {})
        en_aliases = [k for k, _ in sorted(en_candidates.items(), key=lambda kv: (-kv[1], kv[0]))]
        if not en_aliases:
            top_en = bilingual_map.get(sp, {}).get("top_en")
            if top_en:
                en_aliases = [top_en]
        top_inter = [
            {"speaker_norm": other, "cooccurrence_scenes": cnt}
            for other, cnt in sorted(co_counter[sp].items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        ]
        stats.append({
            "speaker_norm": sp,
            "raw_aliases": sorted(speaker_raw_aliases[sp]),
            "en_aliases": en_aliases,
            "dialogue_turns": turns_n,
            "total_chars": speaker_chars[sp],
            "unit_count": len(units_sorted),
            "units": units_sorted,
            "top_interlocutors": top_inter,
        })
    stats.sort(key=lambda x: (-x["dialogue_turns"], -x["total_chars"], x["speaker_norm"]))
    return stats


def resolve_game(game: str, writes: bool = True, verbose: bool = True) -> Dict[str, Any]:
    scenes_path = IR_DIR / game / "scenes_cn.jsonl"
    manifest_path = IR_DIR / game / "manifest.json"
    log_path = IR_DIR / game / "speaker_resolution_log.jsonl"

    manifest = load_manifest(manifest_path)
    known = load_known_chars(game, manifest)
    known_sorted = sorted(known, key=lambda x: (-len(x), x))
    known_regex = build_known_regex(known)
    doll_map = build_doll_scene_map(game, scenes_path)

    out_scenes: List[Dict[str, Any]] = []
    log_entries: List[Dict[str, Any]] = []
    rule_counter: Counter = Counter()
    conf_counter: Counter = Counter()

    with scenes_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            scene = json.loads(line)
            turns = scene.get("turns") or []
            baseline = [baseline_label(t) for t in turns]

            groups: Dict[str, List[int]] = {}
            for pos, t in enumerate(turns):
                if t.get("type") != "dialogue":
                    continue
                label = baseline[pos]
                if label and is_target_label(label, known):
                    groups.setdefault(label, []).append(pos)
            if not groups:
                out_scenes.append(scene)
                continue

            target_labels = set(groups.keys())
            pos_results: Dict[int, Tuple[str, str, str, str]] = {}
            for label, positions in groups.items():
                positions = sorted(positions)
                clusters: List[List[int]] = []
                for p in positions:
                    if clusters and p - clusters[-1][-1] <= CLUSTER_GAP:
                        clusters[-1].append(p)
                    else:
                        clusters.append([p])
                for ci, cluster in enumerate(clusters):
                    res = resolve_group(
                        game, scene, turns, baseline, label, cluster, known,
                        known_sorted, known_regex, target_labels, doll_map,
                        allow_reveal=(ci == len(clusters) - 1),
                    )
                    for p in cluster:
                        pos_results[p] = res

            # 应用结果并生成审计日志（按 turn 顺序）
            for pos, t in enumerate(turns):
                if t.get("type") != "dialogue":
                    continue
                if pos not in pos_results:
                    continue
                label = baseline[pos]
                resolved, conf, rule, evidence = pos_results[pos]
                rule_counter[rule] += 1
                conf_counter[conf] += 1
                is_pure = is_pure_placeholder(label)

                # 仅当 high/medium 时更新 speaker_norm；纯占位符 unknown -> 未知
                if conf in ("high", "medium"):
                    new_norm = resolved
                elif is_pure:
                    new_norm = "未知"
                else:
                    new_norm = label  # 描述性标签无可靠证据时保留原样

                t["speaker_norm"] = new_norm
                t["speaker_resolved"] = resolved
                t["speaker_resolution_confidence"] = conf
                t["speaker_resolution_evidence"] = f"{rule}: {evidence}"

                log_entries.append({
                    "scene_id": scene.get("scene_id"),
                    "unit_id": scene.get("unit_id"),
                    "turn_index": t.get("turn_index"),
                    "speaker_raw": t.get("speaker_raw"),
                    "speaker_resolved": resolved,
                    "confidence": conf,
                    "rule": rule,
                    "evidence": evidence,
                    "text_snippet": (t.get("text_raw") or "")[:80],
                })
            out_scenes.append(scene)

    total_targets = len(log_entries)
    resolved_hi = conf_counter.get("high", 0)
    resolved_med = conf_counter.get("medium", 0)
    unknown = conf_counter.get("unknown", 0)
    resolved_total = resolved_hi + resolved_med
    summary = {
        "game": game,
        "target_turns": total_targets,
        "high": resolved_hi,
        "medium": resolved_med,
        "resolved": resolved_total,
        "unknown": unknown,
        "resolution_rate": (resolved_total / total_targets * 100.0) if total_targets else 0.0,
        "rules": {r: rule_counter.get(r, 0) for r in RULE_NAMES},
    }

    if verbose:
        log("INFO", f"{game}: target={total_targets} resolved={resolved_total} "
                    f"(high={resolved_hi}, medium={resolved_med}) unknown={unknown} "
                    f"rate={summary['resolution_rate']:.2f}%")
        log("INFO", f"{game}: rules=" + json.dumps(summary["rules"], ensure_ascii=False))

    if not writes:
        return summary

    # 写回 scenes_cn.jsonl（原子替换）
    tmp_scenes = scenes_path.with_suffix(".jsonl.tmp")
    with tmp_scenes.open("w", encoding="utf-8") as f:
        for sc in out_scenes:
            f.write(json.dumps(sc, ensure_ascii=False) + "\n")
    tmp_scenes.replace(scenes_path)

    # 写审计日志
    tmp_log = log_path.with_suffix(".jsonl.tmp")
    with tmp_log.open("w", encoding="utf-8") as f:
        for e in log_entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    tmp_log.replace(log_path)

    # 刷新 speaker_stats.json
    stats = compute_speaker_stats(game, out_scenes)
    stats_path = IR_DIR / game / "speaker_stats.json"
    with stats_path.open("w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 重建角色文件夹
    char_summary = rebuild_characters(game, out_scenes, stats, manifest)
    summary["characters"] = char_summary

    if verbose:
        log("OK", f"{game}: IR/log/stats 已刷新，角色目录 {char_summary['dirs']} 个，"
                   f"未建档 {char_summary['unassigned']} 个（其中 未知 项："
                   f"{'有' if char_summary['has_unknown_unassigned'] else '无'}）")
    return summary


# ---------------------------------------------------------------------------
# 角色目录重建（与 parse_corpus.py 对齐，并附带还原审计字段）
# ---------------------------------------------------------------------------

def safe_dir_name(name: str, used: Set[str]) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip()
    s = s.strip(".").strip()
    if not s:
        s = "unnamed"
    if len(s) > 120:
        s = s[:120]
    base = s
    i = 2
    while s in used:
        s = f"{base}_{i}"
        i += 1
    used.add(s)
    return s


def is_generic_label(name: str) -> bool:
    if name == "指挥官":
        return False
    if re.fullmatch(r"[?？\s]+", name):
        return True
    if name in GENERIC_EXACT_LABELS:
        return True
    if re.fullmatch(r"(?:特工|工作人员|人形|路人|士兵|乘客|研究员|守卫)[A-Za-z0-9一二三四五六七八九十]+", name):
        return True
    if re.search(r"的(?:人|女士|先生|男人|女人|男孩|女孩|男生|女生|少年|少女|老者|声音|队员|父亲|母亲|妻子|丈夫|学生|员工)$", name):
        return True
    if any(k in name for k in GENERIC_LABEL_KEYWORDS):
        return True
    return False


def truncate_text(s: str, limit: int = 180) -> str:
    s = s.replace("\n", " / ")
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


def resolution_fields_for_turn(t: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    conf = t.get("speaker_resolution_confidence")
    raw = t.get("speaker_raw")
    norm = t.get("speaker_norm")
    if conf is not None and raw is not None and norm is not None and raw != norm:
        return str(raw), str(conf)
    return None


def rebuild_characters(
    game: str,
    scenes: List[Dict[str, Any]],
    speaker_stats: List[Dict[str, Any]],
    manifest: List[Dict[str, Any]],
) -> Dict[str, Any]:
    game_char_dir = CHAR_DIR / game
    game_char_dir.mkdir(parents=True, exist_ok=True)
    # 清理旧派生角色目录
    for child in list(game_char_dir.iterdir()):
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()

    bilingual_path = IR_DIR / game / "bilingual_speaker_map.json"
    with bilingual_path.open("r", encoding="utf-8") as f:
        bilingual_map = json.load(f)

    unit_meta = {m["unit_id"]: m for m in manifest}

    # 强制 doll 角色映射（来自 gfl2 manifest 的 doll 单元标题）
    forced_names: Dict[str, Dict[str, str]] = {}
    if game == "gfl2":
        for m in manifest:
            uid = m.get("unit_id", "")
            if not uid.startswith("g2-doll-"):
                continue
            cn_title = (m.get("title_cn") or "").strip()
            if cn_title:
                forced_names.setdefault(cn_title, {
                    "unit_id": uid,
                    "cn_title": cn_title,
                    "en_title": (m.get("title_en") or "").strip(),
                })

    # 说话人有效发言数（与 parse_corpus 一致：非缺译非系统）
    speaker_valid_turns: Counter = Counter()
    for sc in scenes:
        for t in sc.get("turns") or []:
            if t.get("type") != "dialogue" or not t.get("speaker_norm"):
                continue
            if not t.get("is_missing_translation") and not t.get("is_system_tip"):
                speaker_valid_turns[t["speaker_norm"]] += 1

    admitted: Dict[str, Dict[str, Any]] = {}
    for st in speaker_stats:
        name = st["speaker_norm"]
        if name in forced_names:
            continue
        if st["dialogue_turns"] < 5:
            continue
        if is_generic_label(name):
            continue
        if speaker_valid_turns.get(name, 0) < 1:
            continue
        admitted[name] = {"forced": False}

    for name, info in forced_names.items():
        admitted[name] = {"forced": True, "doll": info}

    def speaker_stat_or_empty(name: str) -> Dict[str, Any]:
        for st in speaker_stats:
            if st["speaker_norm"] == name:
                return st
        return {
            "speaker_norm": name,
            "raw_aliases": [],
            "en_aliases": [],
            "dialogue_turns": 0,
            "total_chars": 0,
            "unit_count": 0,
            "units": [],
            "top_interlocutors": [],
        }

    scenes_by_speaker: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    speeches_by_speaker: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for sc in scenes:
        turns = sc.get("turns") or []
        sp_set_ordered: List[str] = []
        seen_sp: Set[str] = set()
        for t in turns:
            sp = t.get("speaker_norm")
            if t.get("type") == "dialogue" and sp and sp not in seen_sp:
                seen_sp.add(sp)
                sp_set_ordered.append(sp)
        all_text = "\n".join(t.get("text_raw") or "" for t in turns if not t.get("is_system_tip"))

        # 角色出场索引 / 摘录
        for name in admitted.keys():
            mentions = len(name) >= 2 and name in all_text
            if name not in seen_sp and not mentions:
                continue
            co_speakers = [s for s in sp_set_ordered if s != name]
            turn_count_self = sum(
                1 for t in turns
                if t.get("type") == "dialogue" and t.get("speaker_norm") == name
                and not t.get("is_system_tip") and not t.get("is_missing_translation")
            )
            excerpts: List[Dict[str, Any]] = []
            narration_turns = [t for t in turns if t.get("type") == "narration" and not t.get("is_system_tip")]
            self_turns = [
                t for t in turns
                if t.get("type") == "dialogue" and t.get("speaker_norm") == name
                and not t.get("is_system_tip")
            ]
            other_turns = [
                t for t in turns
                if t.get("type") == "dialogue" and t.get("speaker_norm") != name
                and not t.get("is_system_tip")
            ]
            for t in narration_turns[:2]:
                excerpts.append({
                    "turn_index": t.get("turn_index"),
                    "kind": "narration",
                    "speaker_norm": None,
                    "text": truncate_text(t.get("text_norm") or ""),
                })
            for t in self_turns[:2]:
                ex = {
                    "turn_index": t.get("turn_index"),
                    "kind": "dialogue_self",
                    "speaker_norm": name,
                    "text": truncate_text(t.get("text_norm") or ""),
                }
                rf = resolution_fields_for_turn(t)
                if rf is not None:
                    ex["inferred_from_raw"] = rf[0]
                    ex["resolution_confidence"] = rf[1]
                excerpts.append(ex)
            if len(excerpts) < 4 and other_turns:
                t = other_turns[0]
                excerpts.append({
                    "turn_index": t.get("turn_index"),
                    "kind": "dialogue_other",
                    "speaker_norm": t.get("speaker_norm"),
                    "text": truncate_text(t.get("text_norm") or ""),
                })
            excerpts.sort(key=lambda e: e["turn_index"] if e["turn_index"] is not None else -1)

            exp_row: Dict[str, Any] = {
                "scene_id": sc.get("scene_id"),
                "unit_id": sc.get("unit_id"),
                "unit_title_raw": sc.get("unit_title_raw"),
                "section_title_raw": sc.get("section_title_raw"),
                "timeline_order": sc.get("timeline_order"),
                "co_speakers": co_speakers,
                "turn_count_self": turn_count_self,
                "excerpts": excerpts,
            }
            resolved_self = [
                t for t in self_turns
                if t.get("speaker_norm") == name and resolution_fields_for_turn(t) is not None
            ]
            if resolved_self:
                raws = sorted({str(t.get("speaker_raw")) for t in resolved_self})
                confs = sorted({str(t.get("speaker_resolution_confidence")) for t in resolved_self})
                exp_row["inferred_from_raw"] = raws[0] if len(raws) == 1 else raws
                exp_row["resolution_confidence"] = confs[0] if len(confs) == 1 else confs
            scenes_by_speaker[name].append(exp_row)

        # 角色台词明细
        for idx, t in enumerate(turns):
            if t.get("type") != "dialogue" or not t.get("speaker_norm"):
                continue
            if t.get("speaker_norm") not in admitted:
                continue
            if t.get("is_system_tip") or t.get("is_missing_translation"):
                continue
            before = []
            j = idx - 1
            while j >= 0 and len(before) < 2:
                if not turns[j].get("is_system_tip"):
                    before.append({
                        "speaker_norm": turns[j].get("speaker_norm"),
                        "text_norm": turns[j].get("text_norm"),
                    })
                j -= 1
            before.reverse()
            after = []
            j = idx + 1
            while j < len(turns) and len(after) < 1:
                if not turns[j].get("is_system_tip"):
                    after.append({
                        "speaker_norm": turns[j].get("speaker_norm"),
                        "text_norm": turns[j].get("text_norm"),
                    })
                j += 1
            sp_row: Dict[str, Any] = {
                "scene_id": sc.get("scene_id"),
                "unit_id": sc.get("unit_id"),
                "unit_title_raw": sc.get("unit_title_raw"),
                "section_title_raw": sc.get("section_title_raw"),
                "timeline_order": sc.get("timeline_order"),
                "turn_index": t.get("turn_index"),
                "context_before": before,
                "utterance_raw": t.get("text_raw"),
                "utterance_norm": t.get("text_norm"),
                "context_after": after,
            }
            rf = resolution_fields_for_turn(t)
            if rf is not None:
                sp_row["inferred_from_raw"] = rf[0]
                sp_row["resolution_confidence"] = rf[1]
            speeches_by_speaker[t.get("speaker_norm")].append(sp_row)

    index_entries: List[Dict[str, Any]] = []
    used_dir_names: Set[str] = set()

    admitted_items = sorted(
        admitted.items(),
        key=lambda kv: (-speaker_stat_or_empty(kv[0])["dialogue_turns"], kv[0]),
    )

    for name, info in admitted_items:
        st = speaker_stat_or_empty(name)
        dir_name = safe_dir_name(name, used_dir_names)
        cdir = game_char_dir / dir_name
        cdir.mkdir(parents=True, exist_ok=True)

        top_en = bilingual_map.get(name, {}).get("top_en")
        if not top_en and info.get("forced"):
            top_en = info.get("doll", {}).get("en_title") or None
        if not top_en and st.get("en_aliases"):
            top_en = st["en_aliases"][0]
        en_aliases = list(st.get("en_aliases", []))
        if top_en and top_en not in en_aliases:
            en_aliases.insert(0, top_en)

        doll_unit_ids: List[str] = []
        for mid, mm in unit_meta.items():
            if mm.get("category") == "doll":
                if mm.get("title_cn") == name or (
                    top_en and (mm.get("title_en") or "") == top_en
                ):
                    doll_unit_ids.append(mid)
        if info.get("forced") and info["doll"]["unit_id"] not in doll_unit_ids:
            doll_unit_ids.append(info["doll"]["unit_id"])
        doll_unit_ids = sorted(set(doll_unit_ids))

        mapping_note = None
        if info.get("forced"):
            doll_info = info["doll"]
            slug_en = Path(doll_info["unit_id"]).name.replace("g2-doll-", "")
            title_en = doll_info.get("en_title") or ""
            if slug_en.replace("_", "").lower() != title_en.replace("-", "").replace(" ", "").lower():
                mapping_note = (
                    f"目录名 {doll_info['unit_id']} 的英文标识为 '{slug_en}'，"
                    f"英文标题为 '{title_en}'，中文名为 '{name}'；"
                    "已按中文名统一建档并保留原始目录标识。"
                )
            if bilingual_map.get(name, {}).get("top_en") and top_en != bilingual_map[name]["top_en"]:
                extra = f"双语映射 top_en={bilingual_map[name]['top_en']}，角色英文名={top_en}。"
                mapping_note = (mapping_note + " " + extra) if mapping_note else extra

        profile = {
            "safe_dir_name": dir_name,
            "game": game,
            "name_cn": name,
            "name_en": top_en,
            "aliases_cn": list(st.get("raw_aliases", [])),
            "aliases_en": en_aliases,
            "total_dialogue_turns": st["dialogue_turns"],
            "total_chars": st["total_chars"],
            "unit_count": st["unit_count"],
            "units": st["units"],
            "top_interlocutors": st["top_interlocutors"],
            "has_personal_story": bool(doll_unit_ids),
            "personal_story_unit_ids": doll_unit_ids,
            "forced_doll_profile": bool(info.get("forced")),
            "doll_unit_id": (info.get("doll", {}).get("unit_id") if info.get("forced") else None),
            "doll_unit_title_cn": (info.get("doll", {}).get("cn_title") if info.get("forced") else None),
            "doll_unit_title_en": (info.get("doll", {}).get("en_title") if info.get("forced") else None),
            "mapping_note": mapping_note,
            "doll_directory_mapping": (
                f"{info['doll']['unit_id']} ↔ {name} ↔ {top_en} "
                f"(en_title={info['doll'].get('en_title') or ''})"
                if info.get("forced") else None
            ),
        }
        with (cdir / "profile_raw.json").open("w", encoding="utf-8") as f:
            json.dump(profile, f, ensure_ascii=False, indent=2)
            f.write("\n")

        speeches = sorted(
            speeches_by_speaker.get(name, []),
            key=lambda x: (x.get("timeline_order") or 0, x.get("scene_id") or "", x.get("turn_index") or 0),
        )
        with (cdir / "speeches.jsonl").open("w", encoding="utf-8") as f:
            for sp in speeches:
                f.write(json.dumps(sp, ensure_ascii=False) + "\n")

        exps = sorted(
            scenes_by_speaker.get(name, []),
            key=lambda x: (x.get("timeline_order") or 0, x.get("scene_id") or ""),
        )
        with (cdir / "experiences.jsonl").open("w", encoding="utf-8") as f:
            for ex in exps:
                f.write(json.dumps(ex, ensure_ascii=False) + "\n")

        md_lines: List[str] = []
        md_lines.append(f"# {name} 的经历索引（{game}）")
        md_lines.append("")
        md_lines.append(f"- 英文名：{top_en or '—'}")
        md_lines.append(f"- 台词数：{st['dialogue_turns']}")
        md_lines.append(f"- 字数：{st['total_chars']}")
        md_lines.append(f"- 出现单元数：{st['unit_count']}")
        md_lines.append(f"- 出场小节数：{len(exps)}")
        md_lines.append(f"- 是否有个人剧情：{'是' if doll_unit_ids else '否'}")
        if mapping_note:
            md_lines.append(f"- 映射说明：{mapping_note}")
        md_lines.append("")
        if not exps:
            md_lines.append("（未记录到出场小节。）")
        else:
            current_unit = None
            for ex in exps:
                if ex["unit_id"] != current_unit:
                    current_unit = ex["unit_id"]
                    md_lines.append(
                        f"## {ex['unit_title_raw']}（{ex['unit_id']}，timeline={ex['timeline_order']}）"
                    )
                    md_lines.append("")
                md_lines.append(f"### {ex['section_title_raw'] or '（无标题）'}（{ex['scene_id']}）")
                md_lines.append(f"- 同场角色：{'、'.join(ex['co_speakers']) if ex['co_speakers'] else '—'}")
                md_lines.append(f"- 本人台词数：{ex['turn_count_self']}")
                if ex.get("inferred_from_raw"):
                    md_lines.append(
                        f"- 还原来源：{ex['inferred_from_raw']}（置信度 {ex.get('resolution_confidence')}）"
                    )
                if ex["excerpts"]:
                    md_lines.append("- 摘录：")
                    for e in ex["excerpts"]:
                        label = "旁白" if e["kind"] == "narration" else (e["speaker_norm"] or e["kind"])
                        extra = ""
                        if e.get("inferred_from_raw"):
                            extra = f"（还原自 {e['inferred_from_raw']}）"
                        md_lines.append(f"  - [{label}{extra}] {e['text']}")
                md_lines.append("")
        (cdir / "experiences.md").write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8")

        index_entries.append({
            "dir_name": dir_name,
            "name_cn": name,
            "name_en": top_en,
            "dialogue_turns": st["dialogue_turns"],
            "total_chars": st["total_chars"],
            "unit_count": st["unit_count"],
            "has_personal_story": bool(doll_unit_ids),
            "forced_doll_profile": bool(info.get("forced")),
        })

    index_entries.sort(key=lambda x: (-x["dialogue_turns"], x["name_cn"]))
    with (game_char_dir / "_index.json").open("w", encoding="utf-8") as f:
        json.dump(index_entries, f, ensure_ascii=False, indent=2)
        f.write("\n")

    admitted_names = set(admitted.keys())
    unassigned = []
    has_unknown = False
    for st in speaker_stats:
        name = st["speaker_norm"]
        if name in admitted_names or name in forced_names:
            continue
        reasons = []
        if st["dialogue_turns"] < 5:
            reasons.append("dialogue_turns < 5")
        if is_generic_label(name):
            reasons.append("anonymous/generic label")
        if speaker_valid_turns.get(name, 0) < 1:
            reasons.append("no eligible non-missing/non-system Chinese speeches")
        unassigned.append({
            "speaker_norm": name,
            "raw_aliases": st["raw_aliases"],
            "en_aliases": st["en_aliases"],
            "dialogue_turns": st["dialogue_turns"],
            "total_chars": st["total_chars"],
            "unit_count": st["unit_count"],
            "reason": "; ".join(reasons) or "excluded",
        })
        if name == "未知":
            has_unknown = True
    unassigned.sort(key=lambda x: (-x["dialogue_turns"], x["speaker_norm"]))
    with (game_char_dir / "_unassigned_speakers.json").open("w", encoding="utf-8") as f:
        json.dump(unassigned, f, ensure_ascii=False, indent=2)
        f.write("\n")

    return {
        "dirs": len(index_entries),
        "unassigned": len(unassigned),
        "has_unknown_unassigned": has_unknown,
        "forced_doll_profiles": sum(1 for x in index_entries if x["forced_doll_profile"]),
    }


# ---------------------------------------------------------------------------
# 原始 TXT SHA-256 校验
# ---------------------------------------------------------------------------

def verify_raw_manifest() -> Tuple[bool, int, int, List[str]]:
    if not RAW_MANIFEST_PATH.exists():
        return False, 0, 0, [f"缺少基线清单 {RAW_MANIFEST_PATH}"]
    with RAW_MANIFEST_PATH.open("r", encoding="utf-8") as f:
        manifest = json.load(f)
    files = manifest.get("files") or []
    checked = 0
    matched = 0
    problems: List[str] = []
    for rec in files:
        rel = rec.get("rel_path") or ""
        path = WORKSPACE / rel
        checked += 1
        if not path.is_file():
            problems.append(f"原始文件缺失: {rel}")
            continue
        if path.stat().st_size != int(rec.get("size_bytes", -1)):
            problems.append(f"大小变化: {rel}")
            continue
        actual = sha256_file(path)
        if actual != rec.get("sha256"):
            problems.append(f"SHA-256 变化: {rel}")
            continue
        matched += 1
    if checked != 670 or int(manifest.get("file_count", 0)) != 670:
        problems.append(f"文件计数异常: checked={checked}, manifest.file_count={manifest.get('file_count')}")
    return not problems, checked, matched, problems


# ---------------------------------------------------------------------------
# 执行 / 验证
# ---------------------------------------------------------------------------

def execute() -> int:
    print(SEP)
    print("resolve_speakers.py --execute：开始上下文推测与下游刷新（原始 TXT 只读）")
    print(SEP)
    results = []
    for game in GAMES:
        results.append(resolve_game(game, writes=True, verbose=True))
    print(SEP)
    print("执行完成汇总：")
    for r in results:
        print(
            f"  - {r['game']}: targets={r['target_turns']}, "
            f"high={r['high']}, medium={r['medium']}, unknown={r['unknown']}, "
            f"rate={r['resolution_rate']:.2f}%, rules={json.dumps(r['rules'], ensure_ascii=False)}"
        )
    print(SEP)
    return 0


def verify() -> int:
    print(SEP)
    print("resolve_speakers.py --verify：输出完整性验收")
    print(SEP)
    failures: List[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(name)

    all_summaries: Dict[str, Dict[str, Any]] = {}
    for game in GAMES:
        scenes_path = IR_DIR / game / "scenes_cn.jsonl"
        log_path = IR_DIR / game / "speaker_resolution_log.jsonl"
        stats_path = IR_DIR / game / "speaker_stats.json"
        manifest_path = IR_DIR / game / "manifest.json"

        manifest = load_manifest(manifest_path)
        known = load_known_chars(game, manifest)

        log_rows: Dict[Tuple[str, Any], Dict[str, Any]] = {}
        log_dup = 0
        log_bad_fields = 0
        if log_path.exists():
            with log_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        log_bad_fields += 1
                        continue
                    req = {"scene_id", "unit_id", "turn_index", "speaker_raw",
                           "speaker_resolved", "confidence", "rule", "evidence", "text_snippet"}
                    if not req.issubset(e.keys()) or e.get("rule") not in RULE_NAMES:
                        log_bad_fields += 1
                        continue
                    key = (e.get("scene_id"), e.get("turn_index"))
                    if key in log_rows:
                        log_dup += 1
                    log_rows[key] = e

        target_turns = 0
        missing_fields = 0
        bad_consistency = 0
        log_mismatch = 0
        non_target_with_fields = 0
        rule_counts: Counter = Counter()
        conf_counts: Counter = Counter()
        scenes_list: List[Dict[str, Any]] = []
        raw_changed_in_target = 0

        with scenes_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                sc = json.loads(line)
                scenes_list.append(sc)
                for t in sc.get("turns") or []:
                    if t.get("type") != "dialogue":
                        continue
                    raw = t.get("speaker_raw")
                    is_target = is_target_label(raw, known)
                    has_res_fields = "speaker_resolution_confidence" in t
                    if not is_target:
                        if has_res_fields:
                            non_target_with_fields += 1
                        continue
                    target_turns += 1
                    req = ("speaker_resolved", "speaker_resolution_confidence",
                           "speaker_resolution_evidence")
                    if any(k not in t for k in req):
                        missing_fields += 1
                        continue
                    conf = t.get("speaker_resolution_confidence")
                    res = t.get("speaker_resolved")
                    ev = t.get("speaker_resolution_evidence")
                    if conf not in VALID_CONF or not res or not isinstance(ev, str):
                        bad_consistency += 1
                        continue
                    rule = ev.split(":", 1)[0]
                    if rule not in RULE_NAMES:
                        bad_consistency += 1
                        continue
                    conf_counts[conf] += 1
                    rule_counts[rule] += 1
                    norm = t.get("speaker_norm")
                    if conf in ("high", "medium"):
                        if norm != res:
                            bad_consistency += 1
                    else:
                        if is_pure_placeholder(raw):
                            if norm != "未知":
                                bad_consistency += 1
                        else:
                            if norm != raw:
                                bad_consistency += 1
                    # 审计日志对齐
                    entry = log_rows.get((sc.get("scene_id"), t.get("turn_index")))
                    if entry is None:
                        log_mismatch += 1
                    else:
                        expected_snip = (t.get("text_raw") or "")[:80]
                        if (
                            entry.get("unit_id") != sc.get("unit_id")
                            or entry.get("speaker_raw") != raw
                            or entry.get("speaker_resolved") != res
                            or entry.get("confidence") != conf
                            or entry.get("rule") != rule
                            or entry.get("evidence") != ev.split(": ", 1)[1]
                            or entry.get("text_snippet") != expected_snip
                        ):
                            log_mismatch += 1

        all_summaries[game] = {
            "target_turns": target_turns,
            "rules": dict(rule_counts),
            "confidence": dict(conf_counts),
        }
        check(f"{game} 目标 turn 均含 speaker_resolved/confidence/evidence",
              missing_fields == 0 and target_turns > 0,
              f"targets={target_turns}, missing={missing_fields}")
        check(f"{game} speaker_norm / confidence 一致性",
              bad_consistency == 0 and raw_changed_in_target == 0,
              f"bad={bad_consistency}")
        check(f"{game} 非目标 turn 未被写入推测字段",
              non_target_with_fields == 0,
              f"invalid={non_target_with_fields}")
        expected_log_rows = target_turns
        check(f"{game} 审计日志与 IR 逐 turn 对齐",
              log_bad_fields == 0 and log_dup == 0 and log_mismatch == 0
              and len(log_rows) == expected_log_rows,
              f"log_rows={len(log_rows)}/{expected_log_rows}, mismatch={log_mismatch}, "
              f"dup={log_dup}, bad={log_bad_fields}")

        # speaker_stats 与当前 scenes 一致
        expected_stats = compute_speaker_stats(game, scenes_list)
        actual_stats = json.loads(stats_path.read_text(encoding="utf-8"))
        check(f"{game} speaker_stats.json 已按最新 IR 重算",
              expected_stats == actual_stats,
              f"entries={len(actual_stats)}")

        # 角色目录完整性
        char_dir = CHAR_DIR / game
        idx = json.loads((char_dir / "_index.json").read_text(encoding="utf-8"))
        unassigned = json.loads((char_dir / "_unassigned_speakers.json").read_text(encoding="utf-8"))
        missing_char_files = 0
        dirs_with_bad_json = 0
        for item in idx:
            cdir = char_dir / item["dir_name"]
            for fn in ("profile_raw.json", "speeches.jsonl", "experiences.jsonl", "experiences.md"):
                if not (cdir / fn).exists():
                    missing_char_files += 1
            for fn in ("speeches.jsonl", "experiences.jsonl"):
                p = cdir / fn
                if p.exists():
                    try:
                        with p.open("r", encoding="utf-8") as f:
                            for line in f:
                                if line.strip():
                                    json.loads(line)
                    except Exception:
                        dirs_with_bad_json += 1
        check(f"{game} 角色目录完整且 JSONL 可解析",
              missing_char_files == 0 and dirs_with_bad_json == 0,
              f"dirs={len(idx)}, missing_files={missing_char_files}, bad_json={dirs_with_bad_json}")

        # 已还原发言进入对应角色 speeches / experiences，且附带审计字段
        admitted_names = {item["name_cn"] for item in idx}
        expected_records: Dict[Tuple[str, str, Any], Tuple[str, str, Any]] = {}
        expected_exp_scene_keys: Set[Tuple[str, str]] = set()
        unresolved_pure_raws: Set[str] = set()
        for sc in scenes_list:
            for t in sc.get("turns") or []:
                if t.get("type") != "dialogue":
                    continue
                raw = t.get("speaker_raw")
                if not is_target_label(raw, known):
                    continue
                if t.get("speaker_resolution_confidence") == "unknown" and is_pure_placeholder(raw):
                    unresolved_pure_raws.add(str(raw))
                if t.get("speaker_resolution_confidence") in ("high", "medium"):
                    res = str(t.get("speaker_resolved"))
                    if res not in admitted_names:
                        continue
                    if not t.get("is_system_tip"):
                        expected_exp_scene_keys.add((res, sc.get("scene_id")))
                    if t.get("is_system_tip") or t.get("is_missing_translation"):
                        continue
                    expected_records[(res, sc.get("scene_id"), t.get("turn_index"))] = (
                        str(raw), str(t.get("speaker_resolution_confidence")), sc.get("scene_id")
                    )
        found_speech: Set[Tuple[str, str, Any]] = set()
        found_exp: Set[Tuple[str, str, Any]] = set()
        bad_audit_fields = 0
        speakers_needed = sorted({k[0] for k in expected_records.keys()})
        for sp in speakers_needed:
            cdir = char_dir / sp
            if not cdir.is_dir():
                continue
            sp_path = cdir / "speeches.jsonl"
            if sp_path.exists():
                with sp_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        row = json.loads(line)
                        key = (sp, row.get("scene_id"), row.get("turn_index"))
                        if key in expected_records:
                            exp_raw, exp_conf, _ = expected_records[key]
                            if row.get("inferred_from_raw") == exp_raw and row.get("resolution_confidence") == exp_conf:
                                found_speech.add(key)
                            else:
                                bad_audit_fields += 1
            ex_path = cdir / "experiences.jsonl"
            if ex_path.exists():
                with ex_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        row = json.loads(line)
                        scene_id = row.get("scene_id")
                        keys_here = [k for k in expected_records if k[0] == sp and k[2] == scene_id]
                        for key in keys_here:
                            exp_raw, exp_conf, _ = expected_records[key]
                            # 顶层或 excerpt 任一附带字段，且 excerpt 记录附带字段即算进入
                            row_ok = (
                                row.get("inferred_from_raw") in (exp_raw, [exp_raw])
                                and row.get("resolution_confidence") in (exp_conf, [exp_conf])
                            )
                            ex_ok = False
                            for ex in row.get("excerpts") or []:
                                if (
                                    ex.get("kind") == "dialogue_self"
                                    and ex.get("inferred_from_raw") == exp_raw
                                    and ex.get("resolution_confidence") == exp_conf
                                ):
                                    ex_ok = True
                                    break
                            if row_ok or ex_ok:
                                found_exp.add(key)
                            elif any(
                                ex.get("turn_index") == key[2]
                                for ex in (row.get("excerpts") or [])
                            ):
                                bad_audit_fields += 1
        missing_speech = len(set(expected_records.keys()) - found_speech)
        missing_exp = len(set(expected_records.keys()) - found_exp)
        # experiences 仅保留每小节前2条 self excerpt，因此允许部分已还原 turn 未进入 excerpt；
        # 但至少该角色该 scene 存在 experiences 行（通过 scene 级检查），这里统计缺失但以顶层/摘录命中为准。
        exp_scene_keys = expected_exp_scene_keys
        exp_scene_found: Set[Tuple[str, str]] = set()
        for sp in speakers_needed:
            cdir = char_dir / sp
            exp_path = cdir / "experiences.jsonl"
            if not exp_path.exists():
                continue
            with exp_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    row = json.loads(line)
                    if (sp, row.get("scene_id")) in exp_scene_keys:
                        exp_scene_found.add((sp, row.get("scene_id")))
        missing_exp_scenes = len(exp_scene_keys - exp_scene_found)
        check(f"{game} 高/中置信发言进入对应角色 speeches/experiences 并带 inferred_from_raw",
              missing_speech == 0 and missing_exp_scenes == 0 and bad_audit_fields == 0,
              f"resolved={len(expected_records)}, missing_speech={missing_speech}, "
              f"missing_exp_scene={missing_exp_scenes}, bad_audit={bad_audit_fields}")

        # 未知项归入 _unassigned_speakers.json
        unknown_unassigned = [u for u in unassigned if u.get("speaker_norm") == "未知"]
        unknown_ok = True
        if unresolved_pure_raws:
            unknown_ok = bool(unknown_unassigned)
            if unknown_unassigned:
                raws = set(unknown_unassigned[0].get("raw_aliases") or [])
                unknown_ok = unresolved_pure_raws.issubset(raws)
        check(f"{game} 无法确定的纯占位符归入 _unassigned_speakers.json 的 未知 项",
              unknown_ok,
              f"unknown_unassigned={'是' if unknown_unassigned else '否'}, "
              f"turns={sum(1 for sc in scenes_list for t in sc.get('turns') or [] if t.get('type') == 'dialogue' and t.get('speaker_norm') == '未知')}")

    # 原始 TXT SHA-256
    ok, checked, matched, problems = verify_raw_manifest()
    check("原始 670 个 TXT SHA-256 与 manifest 一致（0 变动）",
          ok and checked == 670 and matched == 670,
          f"matched={matched}/{checked}" + (f", problems={problems[:3]}" if problems else ""))

    print(SEP)
    for game in GAMES:
        s = all_summaries[game]
        print(f"汇总 {game}: targets={s['target_turns']}, rules={json.dumps(s['rules'], ensure_ascii=False)}, "
              f"confidence={json.dumps(s['confidence'], ensure_ascii=False)}")
    if failures:
        print(f"VERIFY FAILED: {len(failures)} 项失败")
        return 1
    print("VERIFY ALL PASS")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="未确定角色发言上下文推测与下游刷新")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--execute", action="store_true", help="执行推测并刷新 IR/日志/统计/角色目录")
    group.add_argument("--verify", action="store_true", help="校验输出完整性与原始 TXT SHA-256")
    group.add_argument("--dry-run", action="store_true", help="仅预览统计，不写入任何文件")
    args = parser.parse_args(argv)
    if args.execute:
        return execute()
    if args.verify:
        return verify()
    if args.dry_run:
        for game in GAMES:
            resolve_game(game, writes=False, verbose=True)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
