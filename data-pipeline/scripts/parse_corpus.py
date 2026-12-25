#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分库结构化解析（IR）与角色个人文件夹建档。

用法：
  python3 scripts/parse_corpus.py --execute   解析 670 个原始 TXT，写出 IR 与角色档案
  python3 scripts/parse_corpus.py --verify    执行完整验收自检（含原始 TXT SHA-256 复核）

约束：
  - 原始语料目录只读，绝不修改任何原始 TXT。
  - 所有派生输出仅写入 data/ir/ 与 data/characters/。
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
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
CORPUS = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"
DATA_DIR = WORKSPACE / "data"
IR_DIR = DATA_DIR / "ir"
CHAR_DIR = DATA_DIR / "characters"
RAW_MANIFEST_PATH = IR_DIR / "raw_manifest_sha256.json"

GAMES = ("gfl1", "gfl2")
EXPECTED_UNITS = {"gfl1": 91, "gfl2": 133}
EXPECTED_RAW_FILES = 670

SEP = "=" * 60

MISSING_PATTERNS = (
    "[无官方中文文本]",
    "[No official English text]",
    "[无官方英文文本]",
    "[No official Chinese text]",
)
MISSING_RE = re.compile("|".join(re.escape(x) for x in MISSING_PATTERNS))
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN_RE = re.compile(r"[A-Za-z]")

SYSTEM_TIP_PATTERNS = [
    re.compile(r"点击右上角.{0,12}跳过"),
    re.compile(r"点击.{0,12}(?:跳过|按钮|界面|查看)"),
    re.compile(r"Tap\s+[\"“']?Skip", re.IGNORECASE),
    re.compile(r"tap.{0,24}(?:skip|top right corner)", re.IGNORECASE),
    re.compile(r"close this interface", re.IGNORECASE),
    re.compile(r"关闭该界面"),
    re.compile(r"^\s*【?系统(?:提示)?】?[:：]"),
    re.compile(r"^\s*【系统提示】"),
    re.compile(r"^\s*(?:Tip|Tips|Tip\d+|TipEX)[:：\s]", re.IGNORECASE),
    re.compile(r"//nTip", re.IGNORECASE),
    re.compile(r"^\s*(?:注意|温馨提示)[:：]"),
    re.compile(r"本关卡|本次活动关卡|活动关卡中|战役规则|积分增加的方式|积分增加仅有|以下为本次战役规则"),
    re.compile(r"^\s*获得道具[:：]"),
    re.compile(r"界面右下角|从左至右依次为"),
    re.compile(r"^\s*The only ways to score points", re.IGNORECASE),
]

# 明显匿名 / 泛化 / 系统标签关键词（用于建档准入过滤；强制保障的 69 个 doll 名不受此限制）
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

CN_COLON_STOP_PREFIXES = (
    "Tip", "Tips", "TipEX", "注意", "备注", "积分", "获得道具", "关卡",
    "情报", "信号", "实验", "当前", "下面", "以下", "本次", "本关",
    "活动", "游戏", "系统", "提示", "警告", "通讯", "广播", "补给",
    "任务", "奖励", "话题", "旁白", "界面", " Tips", "获得", "开放",
    "解锁", "消耗", "消耗", "体力", "重重", "地狱火的目光",
)
CN_COLON_STOP_RE = re.compile(
    r"^(?:Tips?|Tip\d+|TipEX|注意|备注|积分|获得道具|关卡|情报|信号|实验|当前|下面|以下|"
    r"本次|本关|活动|游戏|系统|提示|警告|通讯|广播|补给|任务|奖励|话题|旁白|界面|"
    r"获得|开放|解锁|消耗|第[一二三四五六七八九十0-9]+)"
)
CN_NARRATIVE_START_RE = re.compile(
    r"^(?:她|他|它|我|你|您|这|那|有|在|当|随|经|通|根|按|因|为|对|从|向|把|被|将|让|使|"
    r"如|但|而|也|还|又|就|才|都|很|最|更|不|没|未|曾|下|纸|两门|帕拉蒂斯势力)"
)
EN_NARRATIVE_VERB_RE = re.compile(
    r"\b(?:is|are|was|were|has|have|had|does|do|did|will|would|can|could|should|"
    r"marks?|takes?|sits?|remains?|lies?|stands?|seems?|shows?|reads?|says?|tells?|"
    r"looks?|keeps?|comes?|goes?|contains?|fills?|appears?)\b"
)

CATEGORY_BASE = {
    "main": 0,
    "event": 10000,
    "doll": 20000,
    "side": 30000,
    "other": 40000,
}


# ---------------------------------------------------------------------------
# 基础文本工具
# ---------------------------------------------------------------------------

def read_lines(path: Path) -> list[str]:
    """只读打开 UTF-8 文本，兼容 CRLF/LF，返回不含换行符的行列表。"""
    with path.open("r", encoding="utf-8", newline=None) as f:
        return f.read().split("\n")


def is_separator(line: str) -> bool:
    s = line.strip()
    return len(s) >= 20 and set(s) == {"="}


def cjk_count(s: str) -> int:
    return len(CJK_RE.findall(s))


def latin_count(s: str) -> int:
    return len(LATIN_RE.findall(s))


def looks_english(s: str) -> bool:
    if not s.strip():
        return False
    if any(p in s for p in MISSING_PATTERNS):
        return False
    cjk = cjk_count(s)
    lat = latin_count(s)
    if lat == 0:
        return False
    return cjk <= max(1, int(lat * 0.12))


def normalize_match(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def split_dialogue(line: str, lang: str) -> tuple[str, str] | None:
    """识别 `角色名: 台词` / `角色名：台词`，返回 (speaker_raw, text_content)。"""
    positions = [i for i in (line.find(":"), line.find("：")) if i >= 0]
    if not positions:
        return None
    idx = min(positions)
    colon = line[idx]
    prefix = line[:idx]
    rest = line[idx + 1:]
    speaker = prefix.strip()
    if not speaker or not rest.strip():
        return None

    # 时间戳 / 纯数字开头：15:28 / 0:06 / 9:00AM
    if re.match(r"^\s*\d{1,2}\s*[:：]\s*\d{2}", line):
        return None

    strong = colon == ":" and rest.startswith(" ")
    content = rest[1:] if rest.startswith(" ") else rest

    has_cjk = bool(CJK_RE.search(speaker))
    if lang == "cn" or has_cjk:
        if strong:
            if len(speaker) > 60:
                return None
            if any(ch in speaker for ch in "，。；"):
                return None
            if speaker.startswith(("（", "(")) and not re.fullmatch(r"[（(][？?]+[）)]", speaker):
                return None
            return speaker, content
        # 全角冒号 / 无空格冒号：只接受像人名的短标签
        if len(speaker) > 24:
            return None
        if speaker in CN_COLON_STOP_PREFIXES or CN_COLON_STOP_RE.match(speaker):
            return None
        if any(ch in speaker for ch in "，。；、！？【】（）()[]{}《》“”\"\\/:："):
            return None
        if speaker.startswith(("（", "(", "—", "…", "·", "【")):
            return None
        if CN_NARRATIVE_START_RE.match(speaker):
            return None
        if " " in speaker and len(speaker) > 16:
            return None
        return speaker, content
    else:
        # 英文
        if strong:
            if len(speaker) > 60:
                return None
            if speaker.startswith(("(", "（")) and not re.fullmatch(r"[（(][？?]+[）)]", speaker):
                return None
            if any(ch in speaker for ch in ",;"):
                return None
            if "—" in speaker:
                return None
            if EN_NARRATIVE_VERB_RE.search(speaker):
                return None
            if re.search(r"\.\s", speaker) and (len(speaker) > 25 or len(speaker.split()) >= 6):
                return None
            if speaker.endswith(".") and len(speaker.split()) >= 5:
                return None
            return speaker, content
        # 无空格冒号：严格限制
        if len(speaker) > 30 or " " in speaker:
            return None
        if any(ch in speaker for ch in ",.;:!?()[]{}\"'“”‘’—"):
            return None
        if speaker.startswith(("-", "—", "…", "·")):
            return None
        return speaker, content


def normalize_speaker(speaker_raw: str | None, lang: str) -> str | None:
    if speaker_raw is None:
        return None
    s = speaker_raw.strip()
    if s == "###":
        return "指挥官" if lang == "cn" else "Commander"
    return s


def strip_wrapping_brackets(text: str) -> str | None:
    s = text.strip()
    if len(s) < 2:
        return None
    pairs = (("（", "）"), ("(", ")"))
    for op, cl in pairs:
        if s.startswith(op) and s.endswith(cl):
            depth = 0
            for i, ch in enumerate(s):
                if ch == op:
                    depth += 1
                elif ch == cl:
                    depth -= 1
                    if depth < 0:
                        return None
                    if depth == 0 and i != len(s) - 1:
                        return None
            if depth == 0:
                return s[1:-1]
    return None


ACTION_FW_RE = re.compile(r"（([^（）\n]{1,20})）")
ACTION_ASCII_RE = re.compile(r"\(([^()\n]{1,20})\)")


def convert_actions(text: str) -> str:
    """将台词内常见短动作/神态括号描写转换为 *...*（避免误伤长句说明）。"""
    def repl(m: re.Match[str]) -> str:
        inner = m.group(1)
        if not inner.strip():
            return m.group(0)
        if any(ch in inner for ch in "。！？!?；;"):
            return m.group(0)
        if "：" in inner or ":" in inner:
            return m.group(0)
        # 纯拉丁大写/混合词（如（Kalina）、(UMP40)）通常是专名注释或长描写，不转换；
        # 仅对中文短动作/神态，或全小写英文动作词（如 (sigh)）做 *...* 转换。
        if not CJK_RE.search(inner):
            if not re.fullmatch(r"[a-z][a-z' -]{1,19}", inner.strip()):
                return m.group(0)
        return f"*{inner}*"

    out = ACTION_FW_RE.sub(repl, text)
    out = ACTION_ASCII_RE.sub(repl, out)
    return out


def is_system_tip_text(text: str, speaker_norm: str | None = None) -> bool:
    if speaker_norm in {"【提示】", "【系统提示】", "系统提示", "提示"}:
        return True
    for pat in SYSTEM_TIP_PATTERNS:
        if pat.search(text):
            return True
    return False


def normalize_text(turn_type: str, text_raw: str, lang: str,
                   is_missing: bool, is_system_tip: bool) -> str:
    if turn_type == "narration":
        if is_missing or is_system_tip:
            return text_raw
        inner = strip_wrapping_brackets(text_raw)
        if inner is not None:
            return f"*{inner}*"
        return f"*{text_raw}*"
    # dialogue
    if is_missing or is_system_tip:
        return text_raw
    return convert_actions(text_raw)


# ---------------------------------------------------------------------------
# 原始文件解析
# ---------------------------------------------------------------------------

def extract_sections(lines: list[str]) -> tuple[list[str], list[tuple[str, list[str]]]]:
    headers = [ln.rstrip("\r") for ln in lines[:3]]
    body = lines[3:]
    sep_idx = [i for i, ln in enumerate(body) if is_separator(ln)]
    sections: list[tuple[str, list[str]]] = []
    for k in range(0, len(sep_idx) - 1, 2):
        a = sep_idx[k]
        b = sep_idx[k + 1]
        header_lines = [ln.strip() for ln in body[a + 1:b] if ln.strip()]
        title = " · ".join(header_lines) if header_lines else ""
        end = sep_idx[k + 2] if k + 2 < len(sep_idx) else len(body)
        content = body[b + 1:end]
        sections.append((title, content))
    if not sections:
        # 极端兜底：无分隔线时整篇视为一个小节
        content = [ln for ln in body]
        sections.append(("", content))
    return headers, sections


def parse_content(content: list[str], lang: str) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def start_turn(line: str) -> dict[str, Any]:
        if line.startswith("> "):
            line = line[2:]
        dlg = split_dialogue(line, lang)
        if dlg is not None:
            speaker_raw, text = dlg
            return {
                "type": "dialogue",
                "speaker_raw": speaker_raw,
                "speaker_norm": normalize_speaker(speaker_raw, lang),
                "parts": [text],
            }
        return {
            "type": "narration",
            "speaker_raw": None,
            "speaker_norm": None,
            "parts": [line],
        }

    def finalize(cur: dict[str, Any] | None) -> None:
        if cur is None:
            return
        text_raw = "\n".join(cur["parts"]).strip("\n")
        if not text_raw.strip():
            return
        turn_type = cur["type"]
        speaker_raw = cur["speaker_raw"]
        speaker_norm = cur["speaker_norm"]
        is_missing = bool(MISSING_RE.search(text_raw))
        is_system = is_system_tip_text(text_raw, speaker_norm)
        text_norm = normalize_text(turn_type, text_raw, lang, is_missing, is_system)
        turns.append({
            "turn_index": len(turns),
            "type": turn_type,
            "is_system_tip": bool(is_system),
            "is_missing_translation": bool(is_missing),
            "speaker_raw": speaker_raw,
            "speaker_norm": speaker_norm,
            "text_raw": text_raw,
            "text_norm": text_norm,
        })

    for raw_line in content:
        if raw_line == "":
            finalize(current)
            current = None
            continue
        if raw_line and not raw_line.strip():
            if current is not None:
                current["parts"].append("")
            continue
        if raw_line.startswith((" ", "\t")):
            if current is None:
                current = start_turn(raw_line.lstrip())
            else:
                if raw_line.startswith("    "):
                    cont = raw_line[4:]
                else:
                    cont = raw_line.lstrip()
                current["parts"].append(cont)
            continue
        finalize(current)
        current = start_turn(raw_line)
    finalize(current)
    return turns


def parse_raw_unit(path: Path, lang: str) -> dict[str, Any]:
    lines = read_lines(path)
    headers, raw_sections = extract_sections(lines)
    sections = []
    for idx, (title, content) in enumerate(raw_sections):
        turns = parse_content(content, lang)
        sections.append({
            "section_index": idx,
            "section_title_raw": title,
            "turns": turns,
        })
    return {"headers": headers, "sections": sections}


# ---------------------------------------------------------------------------
# 单元 / 时间线 / 分类
# ---------------------------------------------------------------------------

def category_of(unit_id: str, game: str) -> str:
    if "-doll-" in unit_id:
        return "doll"
    if game == "gfl1":
        if unit_id.startswith("g1-ep-"):
            return "main"
        if unit_id.startswith("g1-ev-"):
            return "event"
        if unit_id.startswith("g1-side-"):
            return "side"
    if game == "gfl2":
        if unit_id.startswith("g2-main-"):
            return "main"
        if unit_id.startswith("g2-event-"):
            return "event"
        if unit_id.startswith("g2-other"):
            return "other"
    return "other"


def natural_key(s: str) -> tuple:
    parts = re.split(r"(\d+(?:\.\d+)?)", s)
    out = []
    for p in parts:
        if not p:
            continue
        try:
            out.append((0, float(p), p))
        except ValueError:
            out.append((1, p.lower(), p))
    return tuple(out)


def main_chapter_key(unit_id: str) -> tuple:
    if unit_id == "g1-ep-PROLOGUE":
        return (-1.0, unit_id)
    m = re.search(r"-ep-(.+)$", unit_id)
    if m:
        raw = m.group(1)
        try:
            return (float(raw), unit_id)
        except ValueError:
            return (99999.0, unit_id)
    m = re.search(r"-main-(\d+(?:\.\d+)?)$", unit_id)
    if m:
        return (float(m.group(1)), unit_id)
    return (99999.0, unit_id)


def compute_timeline_orders(units: list[dict[str, Any]]) -> None:
    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for u in units:
        by_cat[u["category"]].append(u)
    for cat, items in by_cat.items():
        if cat == "main":
            items.sort(key=lambda x: (main_chapter_key(x["unit_id"]), x["unit_id"]))
        else:
            items.sort(key=lambda x: natural_key(x["unit_id"]))
        base = CATEGORY_BASE[cat]
        for idx, u in enumerate(items):
            u["timeline_order"] = base + (idx + 1) * 10


# ---------------------------------------------------------------------------
# 双语说话人映射挖掘
# ---------------------------------------------------------------------------

def parse_cnen_blocks(content: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in content:
        if line == "":
            if cur:
                blocks.append(cur)
                cur = []
        elif not line.strip():
            if cur:
                cur.append("")
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)
    return blocks


def build_bilingual_map_for_game(game: str,
                                 parsed_cn: dict[str, dict[str, Any]],
                                 parsed_en: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """从 *.cn-en.txt 挖掘 CN↔EN 说话人对应。

    cn-en 文件仅在中文行重复中文说话人，英文续行不重复英文说话人；因此把
    cn-en 每个 block 的英文文本与同单元 en 文件 turn 文本做精确/规范化对齐，
    以恢复英文说话人，再累计共现次数。
    """
    # en 文本查找表：(unit_id, section_index) -> {text_key: Counter(en_speaker)}
    en_section_lookup: dict[tuple[str, int], dict[str, Counter]] = {}
    en_unit_lookup: dict[str, dict[str, Counter]] = {}
    for unit_id, data in parsed_en.items():
        unit_map: dict[str, Counter] = {}
        for sec in data["sections"]:
            sec_map: dict[str, Counter] = {}
            for t in sec["turns"]:
                if t["type"] != "dialogue" or t["is_missing_translation"]:
                    continue
                sp = t["speaker_norm"]
                if not sp:
                    continue
                key = normalize_match(t["text_raw"])
                if not key:
                    continue
                sec_map.setdefault(key, Counter())[sp] += 1
                unit_map.setdefault(key, Counter())[sp] += 1
            en_section_lookup[(unit_id, sec["section_index"])] = sec_map
        en_unit_lookup[unit_id] = unit_map

    pair_counts: dict[str, Counter] = defaultdict(Counter)

    for unit_id in sorted(parsed_cn.keys()):
        p_cnen = CORPUS / game / unit_id / f"{unit_id}.cn-en.txt"
        p_en = CORPUS / game / unit_id / f"{unit_id}.en.txt"
        if not p_cnen.exists() or not p_en.exists():
            continue
        lines = read_lines(p_cnen)
        _headers, raw_sections = extract_sections(lines)
        for sec_idx, (_title, content) in enumerate(raw_sections):
            blocks = parse_cnen_blocks(content)
            sec_lookup = en_section_lookup.get((unit_id, sec_idx), {})
            unit_lookup = en_unit_lookup.get(unit_id, {})
            for block in blocks:
                first = block[0]
                first_for_dlg = first[2:] if first.startswith("> ") else first
                dlg = split_dialogue(first_for_dlg, "cn")
                if dlg is None:
                    continue
                cn_speaker_raw, _ = dlg
                cn_speaker = normalize_speaker(cn_speaker_raw, "cn")
                if not cn_speaker:
                    continue
                eng_lines: list[str] = []
                for j, ln in enumerate(block):
                    if j == 0:
                        # 首行是中文说话人行，不可能是纯英文
                        continue
                    if ln == "":
                        eng_lines.append("")
                        continue
                    txt = ln[4:] if ln.startswith("    ") else ln.lstrip()
                    if looks_english(txt):
                        eng_lines.append(txt)
                if not any(x.strip() for x in eng_lines):
                    continue
                key = normalize_match("\n".join(eng_lines))
                candidates = Counter()
                if key and key in sec_lookup:
                    candidates.update(sec_lookup[key])
                if not candidates and key and key in unit_lookup:
                    candidates.update(unit_lookup[key])
                if not candidates:
                    # 逐行兜底匹配
                    for x in eng_lines:
                        k2 = normalize_match(x)
                        if not k2:
                            continue
                        if k2 in sec_lookup:
                            candidates.update(sec_lookup[k2])
                        elif k2 in unit_lookup:
                            candidates.update(unit_lookup[k2])
                if not candidates:
                    continue
                en_speaker = candidates.most_common(1)[0][0]
                pair_counts[cn_speaker][en_speaker] += 1

    result: dict[str, Any] = {}
    for cn_name in sorted(pair_counts.keys()):
        candidates = pair_counts[cn_name]
        if not candidates:
            continue
        total = sum(candidates.values())
        top_sorted = sorted(candidates.items(), key=lambda kv: (-kv[1], kv[0]))
        top_en, top_count = top_sorted[0]
        result[cn_name] = {
            "top_en": top_en,
            "candidates": {k: v for k, v in top_sorted},
            "total_cooccurrence": total,
        }
    return result


# ---------------------------------------------------------------------------
# 角色建档辅助
# ---------------------------------------------------------------------------

def safe_dir_name(name: str, used: set[str]) -> str:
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


def get_doll_dir_map(game: str) -> dict[str, dict[str, str]]:
    """返回 gfl2 g2-doll-* 目录名 -> {cn_title_raw, en_title_raw, unit_id}。"""
    out: dict[str, dict[str, str]] = {}
    if game != "gfl2":
        return out
    base = CORPUS / game
    for d in sorted(base.iterdir()):
        if not d.is_dir() or not d.name.startswith("g2-doll-"):
            continue
        cn_path = d / f"{d.name}.cn.txt"
        en_path = d / f"{d.name}.en.txt"
        cn_title = ""
        en_title = ""
        if cn_path.exists():
            h, _ = extract_sections(read_lines(cn_path))
            cn_title = h[0].strip() if h else ""
        if en_path.exists():
            h, _ = extract_sections(read_lines(en_path))
            en_title = h[0].strip() if h else ""
        out[d.name] = {"unit_id": d.name, "cn_title_raw": cn_title, "en_title_raw": en_title}
    return out


# ---------------------------------------------------------------------------
# 执行主流程
# ---------------------------------------------------------------------------

def build_game(game: str) -> dict[str, Any]:
    game_corpus = CORPUS / game
    game_ir_dir = IR_DIR / game
    game_char_dir = CHAR_DIR / game
    game_ir_dir.mkdir(parents=True, exist_ok=True)
    game_char_dir.mkdir(parents=True, exist_ok=True)

    # 清理旧派生文件（只清理派生目录内容，不动原始语料）
    for child in game_ir_dir.iterdir():
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)
    for child in game_char_dir.iterdir():
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)

    unit_dirs = sorted([d for d in game_corpus.iterdir() if d.is_dir()], key=lambda p: natural_key(p.name))
    parsed_cn: dict[str, dict[str, Any]] = {}
    parsed_en: dict[str, dict[str, Any]] = {}
    unit_meta: dict[str, dict[str, Any]] = {}

    print(f"[{game}] 解析 {len(unit_dirs)} 个单元 ...")
    for d in unit_dirs:
        unit_id = d.name
        cn_path = d / f"{unit_id}.cn.txt"
        en_path = d / f"{unit_id}.en.txt"
        cnen_path = d / f"{unit_id}.cn-en.txt"
        if not cn_path.exists():
            raise SystemExit(f"错误：单元缺少中文文件：{cn_path}")
        cn_data = parse_raw_unit(cn_path, "cn")
        parsed_cn[unit_id] = cn_data
        en_data = parse_raw_unit(en_path, "en") if en_path.exists() else None
        if en_data is not None:
            parsed_en[unit_id] = en_data

        cat = category_of(unit_id, game)
        sec_count = len(cn_data["sections"])
        turn_cn = sum(len(s["turns"]) for s in cn_data["sections"])
        char_cn = sum(len(t["text_raw"]) for s in cn_data["sections"] for t in s["turns"])
        missing_cn = sum(1 for s in cn_data["sections"] for t in s["turns"] if t["is_missing_translation"])
        turn_en = 0
        char_en = 0
        missing_en = 0
        if en_data is not None:
            turn_en = sum(len(s["turns"]) for s in en_data["sections"])
            char_en = sum(len(t["text_raw"]) for s in en_data["sections"] for t in s["turns"])
            missing_en = sum(1 for s in en_data["sections"] for t in s["turns"] if t["is_missing_translation"])
        title_cn = cn_data["headers"][0].strip() if cn_data["headers"] else ""
        title_en = en_data["headers"][0].strip() if en_data is not None and en_data["headers"] else None
        raw_headers = {
            "cn": cn_data["headers"],
            "en": en_data["headers"] if en_data is not None else [],
        }
        meta = {
            "unit_id": unit_id,
            "game": game,
            "category": cat,
            "title_cn": title_cn,
            "title_en": title_en,
            "raw_headers": raw_headers,
            "section_count": sec_count,
            "turn_count_cn": turn_cn,
            "turn_count_en": turn_en,
            "char_count_cn": char_cn,
            "char_count_en": char_en,
            "missing_translation_count": missing_cn + missing_en,
            "missing_translation_count_cn": missing_cn,
            "missing_translation_count_en": missing_en,
            "has_cn": True,
            "has_en": en_data is not None,
            "has_cn_en": cnen_path.exists(),
            "source_rel_path_cn": cn_path.relative_to(WORKSPACE).as_posix(),
            "source_rel_path_en": en_path.relative_to(WORKSPACE).as_posix() if en_data is not None else None,
        }
        unit_meta[unit_id] = meta

    # 计算 timeline_order
    unit_list = list(unit_meta.values())
    compute_timeline_orders(unit_list)
    for m in unit_list:
        unit_meta[m["unit_id"]] = m
    unit_list.sort(key=lambda x: (x["timeline_order"], x["unit_id"]))

    manifest = []
    for m in unit_list:
        # 输出 manifest 必需字段（另保留少量派生辅助字段）
        manifest.append({
            "unit_id": m["unit_id"],
            "game": game,
            "category": m["category"],
            "timeline_order": m["timeline_order"],
            "title_cn": m["title_cn"],
            "title_en": m["title_en"],
            "raw_headers": m["raw_headers"],
            "section_count": m["section_count"],
            "turn_count_cn": m["turn_count_cn"],
            "turn_count_en": m["turn_count_en"],
            "char_count_cn": m["char_count_cn"],
            "char_count_en": m["char_count_en"],
            "missing_translation_count": m["missing_translation_count"],
            "missing_translation_count_cn": m["missing_translation_count_cn"],
            "missing_translation_count_en": m["missing_translation_count_en"],
            "has_cn": m["has_cn"],
            "has_en": m["has_en"],
            "has_cn_en": m["has_cn_en"],
        })

    with (game_ir_dir / "manifest.json").open("w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 写出 scenes_cn.jsonl / scenes_en.jsonl
    def write_scenes(lang: str, out_path: Path) -> list[dict[str, Any]]:
        all_scenes: list[dict[str, Any]] = []
        with out_path.open("w", encoding="utf-8") as f:
            for m in unit_list:
                unit_id = m["unit_id"]
                data = parsed_cn.get(unit_id) if lang == "cn" else parsed_en.get(unit_id)
                if data is None:
                    continue
                source_path = game_corpus / unit_id / f"{unit_id}.{lang}.txt"
                for sec in data["sections"]:
                    scene_obj = {
                        "scene_id": f"{game}:{unit_id}:{sec['section_index']:03d}",
                        "game": game,
                        "category": m["category"],
                        "unit_id": unit_id,
                        "unit_title_raw": m["title_cn"] if lang == "cn" else (m["title_en"] or ""),
                        "section_index": sec["section_index"],
                        "section_title_raw": sec["section_title_raw"],
                        "timeline_order": m["timeline_order"],
                        "source_rel_path": source_path.relative_to(WORKSPACE).as_posix(),
                        "turns": sec["turns"],
                    }
                    all_scenes.append(scene_obj)
                    f.write(json.dumps(scene_obj, ensure_ascii=False) + "\n")
        return all_scenes

    scenes_cn = write_scenes("cn", game_ir_dir / "scenes_cn.jsonl")
    scenes_en = write_scenes("en", game_ir_dir / "scenes_en.jsonl")

    # 双语说话人映射
    bilingual_map = build_bilingual_map_for_game(game, parsed_cn, parsed_en)
    with (game_ir_dir / "bilingual_speaker_map.json").open("w", encoding="utf-8") as f:
        json.dump(bilingual_map, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")

    # -----------------------------------------------------------------------
    # 说话人统计（基于中文主文本）
    # -----------------------------------------------------------------------
    speaker_turns: Counter = Counter()
    speaker_valid_turns: Counter = Counter()
    speaker_chars: Counter = Counter()
    speaker_units: dict[str, set[str]] = defaultdict(set)
    speaker_raw_aliases: dict[str, set[str]] = defaultdict(set)
    scene_speakers: dict[str, set[str]] = {}
    unit_order_map = {m["unit_id"]: m["timeline_order"] for m in unit_list}

    for sc in scenes_cn:
        sp_set: set[str] = set()
        for t in sc["turns"]:
            sp = t["speaker_norm"]
            if t["type"] == "dialogue" and sp:
                speaker_turns[sp] += 1
                speaker_chars[sp] += len(t["text_raw"])
                speaker_units[sp].add(sc["unit_id"])
                if not t["is_missing_translation"] and not t["is_system_tip"]:
                    speaker_valid_turns[sp] += 1
                if t["speaker_raw"] is not None:
                    speaker_raw_aliases[sp].add(t["speaker_raw"])
                sp_set.add(sp)
        scene_speakers[sc["scene_id"]] = sp_set

    # 同场共现次数：两人在同一 scene 均有 dialogue turn 的场景数
    co_counter: dict[str, Counter] = defaultdict(Counter)
    for sc in scenes_cn:
        sp_list = sorted(scene_speakers.get(sc["scene_id"], set()))
        for i, a in enumerate(sp_list):
            for b in sp_list:
                if a != b:
                    co_counter[a][b] += 1

    speaker_stats = []
    for sp, turns_n in speaker_turns.items():
        units_sorted = sorted(speaker_units[sp], key=lambda u: (unit_order_map.get(u, 0), u))
        en_candidates = bilingual_map.get(sp, {}).get("candidates", {})
        top_inter = [
            {"speaker_norm": other, "cooccurrence_scenes": cnt}
            for other, cnt in sorted(co_counter[sp].items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        ]
        speaker_stats.append({
            "speaker_norm": sp,
            "raw_aliases": sorted(speaker_raw_aliases[sp]),
            "en_aliases": [k for k, _ in sorted(en_candidates.items(), key=lambda kv: (-kv[1], kv[0]))],
            "dialogue_turns": turns_n,
            "total_chars": speaker_chars[sp],
            "unit_count": len(units_sorted),
            "units": units_sorted,
            "top_interlocutors": top_inter,
        })
    speaker_stats.sort(key=lambda x: (-x["dialogue_turns"], -x["total_chars"], x["speaker_norm"]))
    with (game_ir_dir / "speaker_stats.json").open("w", encoding="utf-8") as f:
        json.dump(speaker_stats, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # -----------------------------------------------------------------------
    # 角色个人文件夹建档
    # -----------------------------------------------------------------------
    doll_map = get_doll_dir_map(game)
    forced_names: dict[str, dict[str, str]] = {}
    for doll_id, info in doll_map.items():
        cn_title = info["cn_title_raw"]
        if cn_title:
            forced_names.setdefault(cn_title, {
                "unit_id": doll_id,
                "cn_title": cn_title,
                "en_title": info["en_title_raw"],
            })

    # 角色准入集合
    admitted: dict[str, dict[str, Any]] = {}
    for st in speaker_stats:
        name = st["speaker_norm"]
        if name in forced_names:
            continue
        if st["dialogue_turns"] < 5:
            continue
        if is_generic_label(name):
            continue
        if speaker_valid_turns.get(name, 0) < 1:
            # 中文轨全部为缺译占位符/系统提示（如 GFL1 部分英文标签残留），
            # 无法生成非空发言档案，归入未建档并在报告中说明。
            continue
        admitted[name] = {"forced": False}

    for name, info in forced_names.items():
        admitted[name] = {"forced": True, "doll": info}

    # 补充：强制角色若未出现在 speaker_stats，建立零统计基础
    def speaker_stat_or_empty(name: str) -> dict[str, Any]:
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

    # 按中文名定位所有 scenes 中角色出现（发言或名称在文本中出现）
    scenes_by_speaker: dict[str, list[dict[str, Any]]] = defaultdict(list)
    speeches_by_speaker: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # 先建立每个 scene 的 turn 列表（已按 timeline 排序）
    for sc in scenes_cn:
        turns = sc["turns"]
        # 角色发言
        sp_set_ordered: list[str] = []
        seen_sp: set[str] = set()
        for t in turns:
            sp = t["speaker_norm"]
            if t["type"] == "dialogue" and sp and sp not in seen_sp:
                seen_sp.add(sp)
                sp_set_ordered.append(sp)
        # 计算 mention（仅在非系统文本中查找；用于旁白/被提及的出场）
        all_text = "\n".join(t["text_raw"] for t in turns if not t["is_system_tip"])
        all_speakers = set(sp_set_ordered)

        # 非系统 turn 索引列表，用于 context
        non_sys_idx = [i for i, t in enumerate(turns) if not t["is_system_tip"]]

        # 逐角色处理：仅处理已建档角色
        for name in admitted.keys():
            mentions = False
            if len(name) >= 2 and name in all_text:
                mentions = True
            if name not in all_speakers and not mentions:
                continue
            # 过滤仅由全语料偶发字符串命中的极端情况（至少出现在该 scene 文本里已满足）
            co_speakers = [s for s in sp_set_ordered if s != name]
            turn_count_self = sum(
                1 for t in turns
                if t["type"] == "dialogue" and t["speaker_norm"] == name
                and not t["is_system_tip"] and not t["is_missing_translation"]
            )
            # 摘要切片：优先关键旁白 + 本角色发言
            excerpts: list[dict[str, Any]] = []
            narration_turns = [t for t in turns if t["type"] == "narration" and not t["is_system_tip"]]
            self_turns = [
                t for t in turns
                if t["type"] == "dialogue" and t["speaker_norm"] == name
                and not t["is_system_tip"]
            ]
            other_turns = [
                t for t in turns
                if t["type"] == "dialogue" and t["speaker_norm"] != name
                and not t["is_system_tip"]
            ]
            for t in narration_turns[:2]:
                excerpts.append({
                    "turn_index": t["turn_index"],
                    "kind": "narration",
                    "speaker_norm": None,
                    "text": truncate_text(t["text_norm"]),
                })
            for t in self_turns[:2]:
                excerpts.append({
                    "turn_index": t["turn_index"],
                    "kind": "dialogue_self",
                    "speaker_norm": name,
                    "text": truncate_text(t["text_norm"]),
                })
            if len(excerpts) < 4 and other_turns:
                t = other_turns[0]
                excerpts.append({
                    "turn_index": t["turn_index"],
                    "kind": "dialogue_other",
                    "speaker_norm": t["speaker_norm"],
                    "text": truncate_text(t["text_norm"]),
                })
            excerpts.sort(key=lambda e: e["turn_index"])
            scenes_by_speaker[name].append({
                "scene_id": sc["scene_id"],
                "unit_id": sc["unit_id"],
                "unit_title_raw": sc["unit_title_raw"],
                "section_title_raw": sc["section_title_raw"],
                "timeline_order": sc["timeline_order"],
                "co_speakers": co_speakers,
                "turn_count_self": turn_count_self,
                "excerpts": excerpts,
            })

        # 角色发言明细（排除缺译与系统提示）
        for idx, t in enumerate(turns):
            if t["type"] != "dialogue" or not t["speaker_norm"]:
                continue
            if t["speaker_norm"] not in admitted:
                continue
            if t["is_system_tip"] or t["is_missing_translation"]:
                continue
            # context_before: 前最多 2 条非系统 turn
            before = []
            j = idx - 1
            while j >= 0 and len(before) < 2:
                if not turns[j]["is_system_tip"]:
                    before.append({
                        "speaker_norm": turns[j]["speaker_norm"],
                        "text_norm": turns[j]["text_norm"],
                    })
                j -= 1
            before.reverse()
            # context_after: 后最多 1 条非系统 turn
            after = []
            j = idx + 1
            while j < len(turns) and len(after) < 1:
                if not turns[j]["is_system_tip"]:
                    after.append({
                        "speaker_norm": turns[j]["speaker_norm"],
                        "text_norm": turns[j]["text_norm"],
                    })
                j += 1
            speeches_by_speaker[t["speaker_norm"]].append({
                "scene_id": sc["scene_id"],
                "unit_id": sc["unit_id"],
                "unit_title_raw": sc["unit_title_raw"],
                "section_title_raw": sc["section_title_raw"],
                "timeline_order": sc["timeline_order"],
                "turn_index": t["turn_index"],
                "context_before": before,
                "utterance_raw": t["text_raw"],
                "utterance_norm": t["text_norm"],
                "context_after": after,
            })

    # 强制 doll 若有零发言也不会为空，但确保 experiences/speeches 至少有合法内容
    index_entries: list[dict[str, Any]] = []
    used_dir_names: set[str] = set()
    doll_cover: dict[str, str] = {}

    # 排序：台词多的在前，其次名称
    admitted_items = sorted(
        admitted.items(),
        key=lambda kv: (-speaker_stat_or_empty(kv[0])["dialogue_turns"], kv[0]),
    )

    for name, info in admitted_items:
        st = speaker_stat_or_empty(name)
        dir_name = safe_dir_name(name, used_dir_names)
        cdir = game_char_dir / dir_name
        cdir.mkdir(parents=True, exist_ok=True)

        # 英文名：优先双语映射 top_en，其次强制 doll 的英文标题
        top_en = bilingual_map.get(name, {}).get("top_en")
        if not top_en and info.get("forced"):
            top_en = info.get("doll", {}).get("en_title") or None
        if not top_en and st.get("en_aliases"):
            top_en = st["en_aliases"][0]
        en_aliases = list(st.get("en_aliases", []))
        if top_en and top_en not in en_aliases:
            en_aliases.insert(0, top_en)

        # 个人剧情：gfl2 g2-doll-* 目录标题与角色中文名一致，或任意 doll 类单元标题一致
        doll_unit_ids: list[str] = []
        for mid, mm in unit_meta.items():
            if mm["category"] == "doll":
                if mm["title_cn"] == name or (top_en and (mm["title_en"] or "") == top_en):
                    doll_unit_ids.append(mid)
        if info.get("forced") and info["doll"]["unit_id"] not in doll_unit_ids:
            doll_unit_ids.append(info["doll"]["unit_id"])
        doll_unit_ids = sorted(set(doll_unit_ids))

        # doll 目录映射变体说明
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
            "doll_unit_id": info.get("forced", False) and info.get("doll", {}).get("unit_id") or None,
            "doll_unit_title_cn": info.get("forced", False) and info.get("doll", {}).get("cn_title") or None,
            "doll_unit_title_en": info.get("forced", False) and info.get("doll", {}).get("en_title") or None,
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

        # speeches.jsonl 按 timeline_order + scene_id + turn_index 排序
        speeches = sorted(
            speeches_by_speaker.get(name, []),
            key=lambda x: (x["timeline_order"], x["scene_id"], x["turn_index"]),
        )
        with (cdir / "speeches.jsonl").open("w", encoding="utf-8") as f:
            for sp in speeches:
                f.write(json.dumps(sp, ensure_ascii=False) + "\n")

        # experiences.jsonl
        exps = sorted(
            scenes_by_speaker.get(name, []),
            key=lambda x: (x["timeline_order"], x["scene_id"]),
        )
        with (cdir / "experiences.jsonl").open("w", encoding="utf-8") as f:
            for ex in exps:
                f.write(json.dumps(ex, ensure_ascii=False) + "\n")

        # experiences.md
        md_lines: list[str] = []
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
                    md_lines.append(f"## {ex['unit_title_raw']}（{ex['unit_id']}，timeline={ex['timeline_order']}）")
                    md_lines.append("")
                md_lines.append(f"### {ex['section_title_raw'] or '（无标题）'}（{ex['scene_id']}）")
                md_lines.append(f"- 同场角色：{'、'.join(ex['co_speakers']) if ex['co_speakers'] else '—'}")
                md_lines.append(f"- 本人台词数：{ex['turn_count_self']}")
                if ex["excerpts"]:
                    md_lines.append("- 摘录：")
                    for e in ex["excerpts"]:
                        label = "旁白" if e["kind"] == "narration" else (e["speaker_norm"] or e["kind"])
                        md_lines.append(f"  - [{label}] {e['text']}")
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
        if info.get("forced"):
            doll_cover[info["doll"]["unit_id"]] = name

    index_entries.sort(key=lambda x: (-x["dialogue_turns"], x["name_cn"]))
    with (game_char_dir / "_index.json").open("w", encoding="utf-8") as f:
        json.dump(index_entries, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 未建档说话人
    admitted_names = set(admitted.keys())
    unassigned = []
    for st in speaker_stats:
        name = st["speaker_norm"]
        if name in admitted_names:
            continue
        if name in forced_names:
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
    unassigned.sort(key=lambda x: (-x["dialogue_turns"], x["speaker_norm"]))
    with (game_char_dir / "_unassigned_speakers.json").open("w", encoding="utf-8") as f:
        json.dump(unassigned, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # 汇总信息供 stdout / verify 使用
    doll_expected = sorted(doll_map.keys())
    doll_missing = [d for d in doll_expected if d not in doll_cover]
    stats = {
        "game": game,
        "units": len(manifest),
        "scenes_cn": len(scenes_cn),
        "scenes_en": len(scenes_en),
        "sections_cn": sum(len(d["sections"]) for d in parsed_cn.values()),
        "sections_en": sum(len(d["sections"]) for d in parsed_en.values()),
        "turns_cn": sum(m["turn_count_cn"] for m in manifest),
        "turns_en": sum(m["turn_count_en"] for m in manifest),
        "characters": len(index_entries),
        "unassigned": len(unassigned),
        "doll_expected": len(doll_expected),
        "doll_covered": len(doll_cover),
        "doll_missing": doll_missing,
    }
    print(f"[{game}] 完成：单元 {stats['units']}，CN 场景 {stats['scenes_cn']}，"
          f"EN 场景 {stats['scenes_en']}，角色 {stats['characters']}，"
          f"未建档说话人 {stats['unassigned']}，doll 覆盖 {stats['doll_covered']}/{stats['doll_expected']}")
    if doll_missing:
        print(f"[{game}] 警告：doll 未覆盖：{doll_missing}")
    return stats


# ---------------------------------------------------------------------------
# --execute
# ---------------------------------------------------------------------------

def execute() -> int:
    if not CORPUS.is_dir():
        raise SystemExit(f"错误：未找到原始语料目录 {CORPUS}")
    if not RAW_MANIFEST_PATH.exists():
        raise SystemExit(f"错误：缺少原始 SHA-256 基线 {RAW_MANIFEST_PATH}")
    print("开始执行 parse_corpus.py --execute（原始 TXT 只读）...")
    results = []
    for game in GAMES:
        results.append(build_game(game))
    print("全部游戏解析完成：")
    for r in results:
        print(f"  {r['game']}: units={r['units']}, scenes_cn={r['scenes_cn']}, scenes_en={r['scenes_en']}, "
              f"chars={r['characters']}, unassigned={r['unassigned']}")
    return 0


# ---------------------------------------------------------------------------
# --verify
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_jsonl(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if line.strip() == "":
                raise ValueError(f"{path} 第 {lineno} 行为空")
            yield lineno, json.loads(line)


def verify() -> int:
    failures: list[str] = []
    checks: list[str] = []

    def ok(msg: str) -> None:
        checks.append(f"[PASS] {msg}")
        print(f"[PASS] {msg}")

    def fail(msg: str) -> None:
        failures.append(msg)
        print(f"[FAIL] {msg}")

    # 1. SHA-256 原始基线复核
    print("\n=== 1. 原始 TXT SHA-256 不可变复核 ===")
    if not RAW_MANIFEST_PATH.exists():
        fail(f"缺少原始基线文件：{RAW_MANIFEST_PATH}")
    else:
        baseline = json.loads(RAW_MANIFEST_PATH.read_text(encoding="utf-8"))
        files = baseline.get("files", [])
        if baseline.get("file_count") != EXPECTED_RAW_FILES:
            fail(f"基线 file_count={baseline.get('file_count')}，期望 {EXPECTED_RAW_FILES}")
        if len(files) != EXPECTED_RAW_FILES:
            fail(f"基线 files 条目数={len(files)}，期望 {EXPECTED_RAW_FILES}")
        mismatches = []
        for item in files:
            p = WORKSPACE / item["rel_path"]
            if not p.exists():
                mismatches.append((item["rel_path"], "MISSING"))
                continue
            actual = sha256_file(p)
            if actual != item["sha256"]:
                mismatches.append((item["rel_path"], f"{actual} != {item['sha256']}"))
        actual_txt = sorted(p.relative_to(WORKSPACE).as_posix() for p in CORPUS.rglob("*.txt"))
        expected_txt = sorted(item["rel_path"] for item in files)
        extra = sorted(set(actual_txt) - set(expected_txt))
        missing = sorted(set(expected_txt) - set(actual_txt))
        if len(actual_txt) != EXPECTED_RAW_FILES:
            fail(f"原始目录 TXT 文件数={len(actual_txt)}，期望 {EXPECTED_RAW_FILES}")
        if mismatches:
            fail(f"SHA-256 不一致文件数={len(mismatches)}，示例={mismatches[:3]}")
        elif extra or missing:
            fail(f"文件集合不一致：extra={extra[:3]}, missing={missing[:3]}")
        else:
            ok(f"原始 TXT SHA-256 复核：{len(files)}/{len(files)} 完全一致（0 变动）")

    # 2. manifest 数量与结构
    print("\n=== 2. manifest / scenes / 规范化 / 角色目录校验 ===")
    for game in GAMES:
        game_ir = IR_DIR / game
        game_char = CHAR_DIR / game
        manifest_path = game_ir / "manifest.json"
        if not manifest_path.exists():
            fail(f"{game} 缺少 manifest.json")
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected = EXPECTED_UNITS[game]
        if not isinstance(manifest, list):
            fail(f"{game} manifest.json 顶层不是数组")
            continue
        if len(manifest) != expected:
            fail(f"{game} manifest 单元数={len(manifest)}，期望 {expected}")
        else:
            ok(f"{game} manifest 单元数={len(manifest)}/{expected}")
        # 排序与关键字段
        orders = [m.get("timeline_order") for m in manifest]
        if orders != sorted(orders):
            fail(f"{game} manifest 未按 timeline_order 升序")
        required_manifest_keys = {
            "unit_id", "game", "category", "timeline_order", "title_cn", "title_en",
            "raw_headers", "section_count", "turn_count_cn", "turn_count_en",
            "char_count_cn", "char_count_en", "missing_translation_count",
            "has_cn", "has_en", "has_cn_en",
        }
        for m in manifest:
            miss = required_manifest_keys - set(m.keys())
            if miss:
                fail(f"{game} manifest 单元 {m.get('unit_id')} 缺字段 {sorted(miss)}")
                break
            if m.get("game") != game:
                fail(f"{game} manifest 含非本作品 game={m.get('game')}")
                break
        # 分库独立性：确认另一个游戏 unit_id 不混入
        other_game = "gfl2" if game == "gfl1" else "gfl1"
        wrong = [m["unit_id"] for m in manifest if m["unit_id"] in
                 {x["unit_id"] for x in json.loads((IR_DIR / other_game / "manifest.json").read_text(encoding="utf-8"))}]
        if wrong:
            fail(f"{game} manifest 混入另一作品单元：{wrong[:3]}")

        # scenes jsonl
        for lang in ("cn", "en"):
            spath = game_ir / f"scenes_{lang}.jsonl"
            if not spath.exists():
                fail(f"{game} 缺少 {spath.name}")
                continue
            try:
                scene_ids = set()
                n = 0
                for lineno, obj in iter_jsonl(spath):
                    n += 1
                    req = {"scene_id", "game", "category", "unit_id", "unit_title_raw",
                           "section_index", "section_title_raw", "timeline_order",
                           "source_rel_path", "turns"}
                    miss = req - set(obj.keys())
                    if miss:
                        raise ValueError(f"{spath.name} 第 {lineno} 行缺字段 {sorted(miss)}")
                    if obj.get("game") != game:
                        raise ValueError(f"{spath.name} 第 {lineno} 行 game 非 {game}")
                    sid = obj["scene_id"]
                    if sid in scene_ids:
                        raise ValueError(f"{spath.name} scene_id 重复：{sid}")
                    scene_ids.add(sid)
                    if not obj["turns"]:
                        raise ValueError(f"{spath.name} 第 {lineno} 行 turns 为空（{sid}）")
                    for t in obj["turns"]:
                        treq = {"turn_index", "type", "is_system_tip", "is_missing_translation",
                                "speaker_raw", "speaker_norm", "text_raw", "text_norm"}
                        tmiss = treq - set(t.keys())
                        if tmiss:
                            raise ValueError(f"{spath.name} 第 {lineno} 行 turn 缺字段 {sorted(tmiss)}")
                if n == 0:
                    raise ValueError(f"{spath.name} 为空")
                ok(f"{game} {spath.name} 合法非空（{n} 行）")
            except Exception as e:
                fail(f"{game} {spath.name} 校验失败：{e}")

        # 双语映射与说话人统计
        for fn in ("bilingual_speaker_map.json", "speaker_stats.json"):
            fp = game_ir / fn
            if not fp.exists() or fp.stat().st_size == 0:
                fail(f"{game} 缺少或为空：{fn}")
            else:
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if not data:
                        fail(f"{game} {fn} 内容为空")
                    else:
                        ok(f"{game} {fn} 合法非空")
                except Exception as e:
                    fail(f"{game} {fn} JSON 无效：{e}")

        # ### 规范化抽查（全量断言）
        cn_scenes = list(iter_jsonl(game_ir / "scenes_cn.jsonl"))
        en_scenes = list(iter_jsonl(game_ir / "scenes_en.jsonl"))
        hash_count = 0
        for spath, scenes, expected_norm in (
            ("scenes_cn", cn_scenes, "指挥官"),
            ("scenes_en", en_scenes, "Commander"),
        ):
            for _, sc in scenes:
                for t in sc["turns"]:
                    if t["speaker_raw"] == "###":
                        hash_count += 1
                        if t["speaker_norm"] != expected_norm:
                            fail(f"{game} {spath} speaker_raw='###' 但 speaker_norm={t['speaker_norm']} != {expected_norm}")
                            break
        if hash_count > 0:
            ok(f"{game} ### 规范化抽查：{hash_count} 条 speaker_raw 原样保留且 speaker_norm 正确")
        else:
            # 若无 ### 记录，明确记录
            ok(f"{game} 无 speaker_raw='###' 记录（无需规范化）")

        # 旁白括号规范化抽查
        bracket_checked = 0
        dial_action_checked = 0
        bad_norm = 0
        for _, sc in cn_scenes:
            for t in sc["turns"]:
                if t["type"] == "narration" and not t["is_missing_translation"] and not t["is_system_tip"]:
                    s = t["text_raw"].strip()
                    if (s.startswith("（") and s.endswith("）")) or (s.startswith("(") and s.endswith(")")):
                        inner = strip_wrapping_brackets(t["text_raw"])
                        expected = f"*{inner}*" if inner is not None else f"*{t['text_raw']}*"
                        bracket_checked += 1
                        if t["text_norm"] != expected:
                            bad_norm += 1
                            if bad_norm <= 3:
                                fail(f"{game} 旁白括号规范化异常：raw={t['text_raw'][:40]!r} norm={t['text_norm'][:40]!r}")
                if t["type"] == "dialogue" and "（" in t["text_raw"] and "*" in t["text_norm"]:
                    dial_action_checked += 1
        if bracket_checked > 0 and bad_norm == 0:
            ok(f"{game} 括号旁白 raw/norm 抽查：{bracket_checked} 条 *...* 转换正确且 raw 原样")
        elif bracket_checked == 0:
            fail(f"{game} 未找到可校验的括号旁白记录")
        # 再抽查 text_norm 中含 * 的旁白
        star_nar = sum(
            1 for _, sc in cn_scenes for t in sc["turns"]
            if t["type"] == "narration" and t["text_norm"].startswith("*") and t["text_norm"].endswith("*")
        )
        if star_nar == 0:
            fail(f"{game} 未发现旁白 *...* 规范化")
        else:
            ok(f"{game} 旁白 *...* 规范化记录数={star_nar}，台词动作转换记录={dial_action_checked}")

        # 角色目录检查
        if not game_char.is_dir():
            fail(f"{game} 缺少角色目录 {game_char}")
            continue
        for fn in ("_index.json", "_unassigned_speakers.json"):
            fp = game_char / fn
            if not fp.exists() or fp.stat().st_size == 0:
                fail(f"{game} 缺少或为空 {fn}")
        index_entries = json.loads((game_char / "_index.json").read_text(encoding="utf-8"))
        unassigned = json.loads((game_char / "_unassigned_speakers.json").read_text(encoding="utf-8"))
        dirs = sorted([d for d in game_char.iterdir() if d.is_dir()])
        if len(dirs) != len(index_entries):
            fail(f"{game} 角色目录数={len(dirs)} 与 _index 条目数={len(index_entries)} 不一致")
        else:
            ok(f"{game} 角色目录数={len(dirs)} 与 _index 一致")
        bad_dirs = []
        empty_files = []
        profile_speakers = set()
        doll_covered = set()
        for d in dirs:
            for fn in ("profile_raw.json", "speeches.jsonl", "experiences.jsonl", "experiences.md"):
                fp = d / fn
                if not fp.exists():
                    bad_dirs.append((d.name, "missing " + fn))
                elif fp.stat().st_size == 0:
                    empty_files.append((d.name, fn))
            # profile parse
            try:
                prof = json.loads((d / "profile_raw.json").read_text(encoding="utf-8"))
                profile_speakers.add(prof.get("name_cn"))
                for did in prof.get("personal_story_unit_ids", []):
                    doll_covered.add(did)
                for k in ("name_cn", "name_en", "aliases_cn", "aliases_en", "total_dialogue_turns",
                          "total_chars", "units", "top_interlocutors", "has_personal_story"):
                    if k not in prof:
                        bad_dirs.append((d.name, "profile missing key " + k))
            except Exception as e:
                bad_dirs.append((d.name, f"profile JSON error: {e}"))
            # jsonl validate + non-empty
            for fn in ("speeches.jsonl", "experiences.jsonl"):
                fp = d / fn
                try:
                    lines = list(iter_jsonl(fp))
                    if fn == "speeches.jsonl" and len(lines) == 0:
                        empty_files.append((d.name, fn + "(0 lines)"))
                except Exception as e:
                    bad_dirs.append((d.name, f"{fn} error: {e}"))
        if bad_dirs:
            fail(f"{game} 角色目录异常：{bad_dirs[:5]}")
        elif empty_files:
            fail(f"{game} 角色目录存在空文件：{empty_files[:5]}")
        else:
            ok(f"{game} 所有 {len(dirs)} 个角色目录均含 4 文件且无空文件异常")

        # 69 doll 覆盖核验（gfl2）
        if game == "gfl2":
            manifest_doll = [m["unit_id"] for m in manifest if m["category"] == "doll"]
            if len(manifest_doll) != 69:
                fail(f"gfl2 manifest doll 单元数={len(manifest_doll)}，期望 69")
            expected_doll = sorted([p.name for p in (CORPUS / "gfl2").iterdir()
                                    if p.is_dir() and p.name.startswith("g2-doll-")])
            missing_cover = [d for d in expected_doll if d not in doll_covered]
            if missing_cover:
                fail(f"gfl2 以下 g2-doll-* 未建档：{missing_cover}")
            else:
                ok(f"gfl2 全部 {len(expected_doll)} 个 g2-doll-* 目录均已建档覆盖")

    print("\n=== 3. 验收结论 ===")
    if failures:
        print(f"验收失败：{len(failures)} 项")
        for fmsg in failures:
            print("  -", fmsg)
        return 1
    print(f"验收全部通过（{len(checks)} 项检查）。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="少女前线剧情语料结构化解析（IR）与角色建档")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--execute", action="store_true", help="解析原始 TXT 并生成 IR/角色档案")
    group.add_argument("--verify", action="store_true", help="校验产出与原始 TXT SHA-256 基线")
    args = parser.parse_args()
    if args.execute:
        return execute()
    if args.verify:
        return verify()
    return 1


if __name__ == "__main__":
    sys.exit(main())
