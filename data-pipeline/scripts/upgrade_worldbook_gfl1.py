#!/usr/bin/env python3
"""升级《少女前线》(GFL1) 世界书与双语触发词表至 V2 叙事版。

数据来源（只读）：
  - data/summaries/gfl1/unit_summaries.jsonl            (91 单元总纲)
  - data/characters/gfl1/<name>/arc_dossier.json        (239 名 Tier 1 档案)
  - data/characters/gfl1/<name>/profile_raw.json        (别名/英文名/台词统计)
  - data/ir/gfl1/manifest.json                          (章节标题/分类)
  - data/ir/gfl1/bilingual_speaker_map.json             (中英说话人映射)

产物：
  - data/roleplay/gfl1/worldbook_gfl1.json
  - data/roleplay/gfl1/trigger_keys_bilingual.json
  - output/worldbook/worldbook_gfl1.json                (同步交付)
  - output/worldbook/trigger_keys_bilingual.json        (同步交付)

仅依赖 Python 3 标准库；不修改原始语料，不改动 gfl2 / kb_export。

用法：
  python3 scripts/upgrade_worldbook_gfl1.py --execute
  python3 scripts/upgrade_worldbook_gfl1.py --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
CORPUS = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"
DATA_IR = WORKSPACE / "data" / "ir"
DATA_CHAR = WORKSPACE / "data" / "characters" / "gfl1"
DATA_ROLEPLAY = WORKSPACE / "data" / "roleplay" / "gfl1"
DATA_SUMMARIES = WORKSPACE / "data" / "summaries" / "gfl1"
OUTPUT_DIR = WORKSPACE / "output" / "worldbook"
RAW_SHA_MANIFEST = DATA_IR / "raw_manifest_sha256.json"

GAME = "gfl1"
GAME_LABEL = "少女前线(GFL1)"
WB_PATH = DATA_ROLEPLAY / "worldbook_gfl1.json"
TRIGGER_PATH = DATA_ROLEPLAY / "trigger_keys_bilingual.json"
OUT_WB_PATH = OUTPUT_DIR / "worldbook_gfl1.json"
OUT_TRIGGER_PATH = OUTPUT_DIR / "trigger_keys_bilingual.json"

MAX_CONTENT_TARGET = 550
MAX_CONTENT_HARD = 600
MIN_CONTENT_TARGET = 200

CATEGORY_LABEL = {"main": "主线", "event": "活动", "side": "支线", "other": "其他"}
COMMENT_PREFIX = {"main": "章节", "event": "活动", "side": "支线", "other": "其他"}

REQUIRED_ENTRY_FIELDS = (
    "uid",
    "key",
    "keysecondary",
    "comment",
    "content",
    "constant",
    "selective",
    "order",
    "position",
    "disable",
    "probability",
    "useProbability",
    "depth",
    "group",
)

KEY_STOPWORDS = {
    "未知", "未知对象", "旁白", "少女", "少年", "女孩", "男孩", "女人", "男人",
    "老者", "老人", "孩子", "声音", "她", "他", "我", "你", "你们", "我们",
    "大家", "众人", "某人", "有人",
}

# 原始 11 条 GFL1 阵营/设定词条配置（保留并增强，不删减）。
LORE_CONFIGS = [
    {
        "id": "griffin",
        "name_cn": "格里芬",
        "name_en": "Griffin / G&K",
        "title": "格里芬 / Griffin / G&K",
        "keys": ["格里芬", "Griffin", "G&K", "格里芬与克鲁格", "格里芬与克鲁格私人军事承包商"],
        "patterns": ["格里芬与克鲁格", "格里芬", "Griffin", "G&K"],
        "gloss": "私人军事承包商，指挥官与战术人形部队的所属组织，后经历解散、通缉与重组。",
    },
    {
        "id": "sangvis",
        "name_cn": "铁血工造",
        "name_en": "Sangvis Ferri",
        "title": "铁血工造 / Sangvis Ferri",
        "keys": ["铁血工造", "铁血", "Sangvis Ferri", "Sangvis"],
        "patterns": ["铁血工造", "铁血", "Sangvis"],
        "gloss": "曾与格里芬齐名的人形制造商，失控后成为敌对铁血势力，拥有头目与量产机械部队。",
    },
    {
        "id": "paradeus",
        "name_cn": "帕拉蒂斯",
        "name_en": "Paradeus",
        "title": "帕拉蒂斯 / Paradeus",
        "keys": ["帕拉蒂斯", "Paradeus"],
        "patterns": ["帕拉蒂斯", "Paradeus"],
        "gloss": "以宗教化组织形态活动的神秘势力，与涅托、坍塌技术及多起阴谋密切相关。",
    },
    {
        "id": "white_cult",
        "name_cn": "白教 / 涅托",
        "name_en": "White Cult / Nyto",
        "title": "白教 / 白涅托 / 涅托（Nyto）",
        "keys": ["白教", "白涅托", "白尼托", "白色涅托", "涅托", "Nyto", "白色人偶"],
        "patterns": ["白色涅托", "白涅托", "白尼托", "白教", "涅托", "Nyto"],
        "gloss": "帕拉蒂斯相关的教团与涅托人形体系；涅托多作为执行者、容器或祭祀性角色出现。",
    },
    {
        "id": "squad404",
        "name_cn": "404小队",
        "name_en": "Squad 404",
        "title": "404小队 / Squad 404",
        "keys": ["404小队", "404", "Squad 404"],
        "patterns": ["404小队", "Squad 404", "404"],
        "gloss": "由 UMP45、UMP9、HK416、G11 等组成的独立行动小队，承接灰色委托并周旋于各方之间。",
    },
    {
        "id": "ar_team",
        "name_cn": "AR小队",
        "name_en": "AR Team",
        "title": "AR小队 / AR Team",
        "keys": ["AR小队", "AR Team", "AR小组"],
        "patterns": ["AR小队", "AR小组", "AR Team"],
        "gloss": "以 M4A1 为核心、包含 AR15、M4 SOPMOD II、M16A1、RO635 的特殊人形小队。",
    },
    {
        "id": "defy",
        "name_cn": "忤逆小队",
        "name_en": "Task Force DEFY",
        "title": "忤逆小队 / Task Force DEFY",
        "keys": ["忤逆小队", "忤逆", "Task Force DEFY", "DEFY"],
        "patterns": ["忤逆小队", "Task Force DEFY", "DEFY", "忤逆"],
        "gloss": "由 AK12、AN94、AK15 等精锐人形组成的特种小队，作风冷峻，执行高风险任务。",
    },
    {
        "id": "kcco",
        "name_cn": "KCCO / 军方",
        "name_en": "KCCO / Military",
        "title": "KCCO / 军方",
        "keys": ["KCCO", "军方", "正规军", "军队", "军方部队"],
        "patterns": ["KCCO", "军方", "正规军"],
        "gloss": "人类正规军事力量与相关机构，在多起事件中与格里芬既合作又对立，并介入坍塌技术事务。",
    },
    {
        "id": "collapse_fluid",
        "name_cn": "坍塌液",
        "name_en": "Collapse Fluid",
        "title": "坍塌液 / Collapse Fluid",
        "keys": ["坍塌液", "坍缩液", "Collapse Fluid", "坍塌污染", "坍塌"],
        "patterns": ["Collapse Fluid", "坍塌液", "坍缩液", "坍塌"],
        "gloss": "引发坍塌污染与异变的高危物质，是世界观冲突、污染区形成与各类实验的核心要素。",
    },
    {
        "id": "s09",
        "name_cn": "S09区",
        "name_en": "Sector 09",
        "title": "S09区 / Sector 09",
        "keys": ["S09区", "S09", "Sector 09", "第9区"],
        "patterns": ["S09区", "S09", "Sector 09"],
        "gloss": "剧情早期的重要行动区域，格里芬与铁血等多方势力围绕该区展开一系列遭遇与战役。",
    },
    {
        "id": "mental_cloud",
        "name_cn": "心智云图 / 心智升级",
        "name_en": "Neural Cloud / Neural Upgrade",
        "title": "心智云图 / 心智升级",
        "keys": ["心智云图", "心智升级", "Neural Cloud", "Neural Upgrade", "心智"],
        "patterns": ["心智云图", "心智升级", "Neural Cloud", "Neural Upgrade", "心智"],
        "gloss": "战术人形的意识、记忆与运算架构；心智升级可带来能力跃迁，也伴随人格与记忆风险。",
    },
]

# AR 小队（5 人）与 404 小队（4 人）验收覆盖清单。
AR_TEAM = ["M4A1", "AR15", "M4 SOPMOD II", "M16A1", "RO635"]
SQUAD_404 = ["UMP45", "UMP9", "HK416", "G11"]


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def clean_ws(text) -> str:
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def shorten(text: str, limit: int) -> str:
    text = clean_ws(text)
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1].rstrip("、，；：,;: ｜") + "…"


def has_word(text: str) -> bool:
    return any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text)


def clean_key_token(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    t = clean_ws(raw)
    if not t:
        return None
    t = t.strip("\"'“”‘’")
    t = re.sub(r"[?？!！。.,，…·]+$", "", t).strip()
    if len(t) < 2 or len(t) > 60:
        return None
    if not has_word(t):
        return None
    if any(x in t for x in ("？？", "??", "██", "■■", "□□", "###", "***", "?", "？")):
        return None
    if t in KEY_STOPWORDS:
        return None
    if t.endswith("的声音") or t.endswith("声音") or "女声" in t or "男声" in t:
        return None
    if t.endswith(("少女", "少年", "女孩", "男孩", "女人", "男人", "人形")):
        return None
    return t


def add_key(keys: list[str], seen: set[str], raw) -> None:
    t = clean_key_token(raw)
    if t and t not in seen:
        seen.add(t)
        keys.append(t)


def add_canonical_key(keys: list[str], seen: set[str], raw) -> None:
    """规范名（角色名/标题/unit_id）允许单字符或含官方标点，但仍过滤占位符。"""
    if not isinstance(raw, str):
        return
    t = clean_ws(raw)
    if not t or len(t) > 60 or not has_word(t):
        return
    if any(x in t for x in ("？？", "??", "██", "■■", "□□", "###", "***")):
        return
    if t not in seen:
        seen.add(t)
        keys.append(t)


def make_entry(uid, keys, comment, content, order, group, extra=None):
    entry = {
        "uid": uid,
        "key": keys,
        "keysecondary": [],
        "comment": comment,
        "content": content,
        "constant": False,
        "selective": True,
        "order": order,
        "position": 0,
        "disable": False,
        "probability": 100,
        "useProbability": True,
        "depth": 4,
        "group": group,
    }
    if extra:
        for k, v in extra.items():
            if v is not None:
                entry[k] = v
    return entry


def join_within(items: list[str], sep: str, budget: int, max_items: int) -> str:
    """按顺序选取完整条目拼接，避免把单个标签/关系从中间截断。"""
    chosen: list[str] = []
    for item in items:
        item = clean_ws(item)
        if not item:
            continue
        if len(chosen) >= max_items:
            break
        candidate = sep.join(chosen + [item])
        if len(candidate) <= budget:
            chosen.append(item)
        elif not chosen:
            chosen.append(shorten(item, max(4, budget)))
            break
        else:
            break
    return sep.join(chosen)


def format_quote(text: str) -> str:
    q = clean_ws(text)
    if not q:
        return ""
    if not q.startswith(("「", "“", '"')):
        q = f"「{q}」"
    return q


def fit_fields(header: str, fields: list[tuple[str, str]], max_len: int = MAX_CONTENT_TARGET) -> str:
    """拼接 header 与带标签字段，并在超长时优先压缩最长字段。"""
    texts = {label: clean_ws(text) for label, text in fields if clean_ws(text)}
    order = [label for label, _ in fields if label in texts]

    def render() -> str:
        parts = [header]
        for label in order:
            if texts.get(label):
                parts.append(f"{label}：{texts[label]}")
        return "｜".join(parts)

    content = render()
    while len(content) > max_len and texts:
        label = max(order, key=lambda k: len(texts.get(k, "")))
        cur = texts.get(label, "")
        if len(cur) <= 8:
            break
        excess = len(content) - max_len
        new_len = max(8, len(cur) - max(8, excess))
        if new_len >= len(cur):
            new_len = len(cur) - 1
        texts[label] = shorten(cur, new_len)
        content = render()
    if len(content) > max_len:
        content = shorten(content, max_len)
    return content


def select_stage_titles(stages: list[dict], max_count: int = 4) -> list[str]:
    n = len(stages)
    if n == 0:
        return []
    if n <= max_count:
        indices = list(range(n))
    else:
        # 均匀抽取，覆盖早期、发展与后期关键阶段
        indices = sorted({int(round(i * (n - 1) / (max_count - 1))) for i in range(max_count)})
    titles = []
    for idx in indices:
        title = shorten(stages[idx].get("stage") or "", 24)
        if title and title not in titles:
            titles.append(title)
    return titles


def load_units():
    path = DATA_SUMMARIES / "unit_summaries.jsonl"
    units = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                units.append(json.loads(line))
    return units


def load_dossiers():
    rows = []
    for dossier_path in sorted(DATA_CHAR.glob("*/arc_dossier.json")):
        char_dir = dossier_path.parent
        dossier = load_json(dossier_path)
        profile_path = char_dir / "profile_raw.json"
        profile = load_json(profile_path) if profile_path.exists() else {}
        rows.append((char_dir.name, dossier, profile))
    return rows


def build_character_keys(name_cn, name_en, profile, bilingual_map):
    keys: list[str] = []
    seen: set[str] = set()
    add_canonical_key(keys, seen, name_cn)
    add_canonical_key(keys, seen, name_en)
    for alias in profile.get("merged_aliases") or []:
        add_key(keys, seen, alias)
    for alias in profile.get("aliases_cn") or []:
        add_key(keys, seen, alias)
    # 英文名与双语映射高频候选
    bm = bilingual_map.get(name_cn) or bilingual_map.get(profile.get("safe_dir_name") or "") or {}
    add_key(keys, seen, bm.get("top_en"))
    cands = bm.get("candidates") or {}
    total = bm.get("total_cooccurrence") or 0
    threshold = max(3, int(total * 0.03)) if total else 3
    for cand, cnt in sorted(cands.items(), key=lambda kv: (-kv[1], kv[0])):
        if total and cnt >= threshold:
            add_key(keys, seen, cand)
        elif not total:
            add_key(keys, seen, cand)
    if profile.get("doll_unit_title_en"):
        add_key(keys, seen, profile.get("doll_unit_title_en"))
    if not keys:
        add_canonical_key(keys, seen, name_cn)
    if not keys:
        keys = [name_cn or "未命名角色"]
    return keys


def build_character_content(name_cn, name_en, dossier, profile, units, units_by_id):
    name_seg = f"{name_cn} / {name_en}" if name_en and name_en != name_cn else name_cn
    header = f"{GAME_LABEL}角色｜{name_seg}"

    traits = [shorten(t, 40) for t in (dossier.get("personality_traits") or []) if clean_ws(t)][:6]
    stages = dossier.get("stages") or []
    stage_titles = select_stage_titles(stages, 4)
    tps = [shorten(t, 85) for t in (dossier.get("key_turning_points") or []) if clean_ws(t)][:2]
    rels = []
    for rel in (dossier.get("relationships") or [])[:4]:
        char = clean_ws(rel.get("character") or "")
        relation = clean_ws(rel.get("relation") or "")
        if not char:
            continue
        item = f"{char}（{relation}）" if relation else char
        rels.append(shorten(item, 26))
    quotes = []
    for q in (dossier.get("representative_quotes") or [])[:2]:
        text = format_quote(q.get("quote") or "")
        if text:
            quotes.append(shorten(text, 55))

    fields = []
    if traits:
        fields.append(("性格", join_within(traits, "、", 85, 5)))
    if stage_titles:
        fields.append(("经历", join_within(stage_titles, " → ", 85, 4)))
    if tps:
        fields.append(("转折", join_within([t.rstrip("。；; ") for t in tps], "；", 125, 2)))
    if rels:
        fields.append(("关系", join_within(rels, "、", 80, 4)))
    if quotes:
        fields.append(("原话", join_within(quotes, "；", 105, 2)))
    fields = [(label, text) for label, text in fields if text]

    # 档案为空（例如史蒂文斯520）时，回退到 unit_summaries 的真实角色弧光。
    if not fields:
        matched = []
        for unit in units:
            exact = None
            fallback = None
            for cast_name, arc in (unit.get("main_cast_arcs") or {}).items():
                if name_cn in cast_name:
                    exact = (unit, cast_name, arc)
                    break
                if fallback is None and name_cn in (arc or ""):
                    fallback = (unit, cast_name, arc)
            picked = exact or fallback
            if picked:
                matched.append(picked)
        if matched:
            unit, cast_name, arc = matched[0]
            fields.append(("活跃", f"{unit.get('unit_title')}（{cast_name}）"))
            fields.append(("经历", shorten(arc, 300)))
            covered = [units_by_id[u]["unit_title"] for u in (dossier.get("covered_units") or []) if u in units_by_id]
            if covered:
                fields.append(("登场", "、".join(shorten(t, 14) for t in covered[:6])))
            elif len(matched) > 1:
                titles = "、".join(shorten(u.get("unit_title") or u["unit_id"], 14) for u, _, _ in matched[1:4])
                fields.append(("其他登场", titles))
        else:
            covered = [units_by_id[u]["unit_title"] for u in (dossier.get("covered_units") or []) if u in units_by_id]
            if covered:
                fields.append(("活跃", "、".join(shorten(t, 14) for t in covered[:4])))

    content = fit_fields(header, fields, MAX_CONTENT_TARGET)

    # 稀疏档案补足到 200 字符目标（仅使用档案/总纲已有事实）。
    if len(content) < MIN_CONTENT_TARGET:
        extra_bits = []
        if stages and clean_ws(stages[0].get("summary")):
            extra_bits.append(("阶段", shorten(stages[0]["summary"], 180)))
        if not any(label in ("其他登场", "登场") for label, _ in fields):
            covered = [units_by_id[u]["unit_title"] for u in (dossier.get("covered_units") or []) if u in units_by_id]
            if covered:
                extra_bits.append(("登场", "、".join(shorten(t, 14) for t in covered[:4])))
        if extra_bits:
            content = fit_fields(content, extra_bits, MAX_CONTENT_TARGET)
    if len(content) > MAX_CONTENT_TARGET:
        content = shorten(content, MAX_CONTENT_TARGET)
    return content


def build_arc_entry(uid, unit, manifest_item):
    unit_id = unit["unit_id"]
    category = unit.get("category") or manifest_item.get("category") or "other"
    title_cn = clean_ws(unit.get("unit_title") or manifest_item.get("title_cn") or unit_id)
    title_en = clean_ws(manifest_item.get("title_en") or "")
    if title_en.lower() in ("none", "null"):
        title_en = ""
    title_seg = f"{title_cn} / {title_en}" if title_en and title_en != title_cn else title_cn
    type_label = CATEGORY_LABEL.get(category, category)
    header = f"{GAME_LABEL}{type_label}｜{unit_id}｜{title_seg}"

    overview = shorten(unit.get("overview") or "", 310)
    tps = [clean_ws(t).rstrip("。；; ") for t in (unit.get("turning_points") or []) if clean_ws(t)][:3]
    tp_text = shorten("；".join(tps), 145) if tps else ""
    cast_names = list((unit.get("main_cast_arcs") or {}).keys())
    cast_text = shorten("、".join(shorten(n, 12) for n in cast_names[:8]), 100) if cast_names else ""

    fields = []
    if overview:
        fields.append(("概述", overview))
    if tp_text:
        fields.append(("转折", tp_text))
    if cast_text:
        fields.append(("角色弧光", cast_text))
    content = fit_fields(header, fields, MAX_CONTENT_TARGET)
    if len(content) < MIN_CONTENT_TARGET and unit.get("overview"):
        content = fit_fields(header, [("概述", unit["overview"])] + fields[1:], MAX_CONTENT_TARGET)
    return content, category, title_cn, title_en


def build_arc_keys(unit_id, title_cn, title_en):
    keys: list[str] = []
    seen: set[str] = set()
    add_canonical_key(keys, seen, title_cn)
    add_canonical_key(keys, seen, title_en)
    add_canonical_key(keys, seen, unit_id)
    add_key(keys, seen, title_cn)
    add_key(keys, seen, title_en)
    if title_cn:
        stripped = re.sub(r"^EP\s*[\d.]+\s*", "", title_cn).strip()
        if stripped and stripped != title_cn:
            add_key(keys, seen, stripped)
    if title_en and title_en.lower() != "none":
        stripped_en = re.sub(r"^EP\s*[\d.]+\s*", "", title_en).strip()
        stripped_en = re.sub(r"^Chapter\s+[\d.]+\s*", "", stripped_en, flags=re.I).strip()
        if stripped_en and stripped_en != title_en:
            add_key(keys, seen, stripped_en)
    if not keys:
        keys = [unit_id or title_cn or "未命名单元"]
    return keys


def find_lore_snippet(unit, rx):
    for tp in unit.get("turning_points") or []:
        if rx.search(tp or ""):
            return clean_ws(tp)
    overview = clean_ws(unit.get("overview") or "")
    for sentence in re.split(r"(?<=[。！？])", overview):
        if rx.search(sentence):
            return clean_ws(sentence)
    return overview


def build_lore_entry(uid, cfg, units):
    pats = sorted({p for p in cfg.get("patterns") or [] if p}, key=len, reverse=True)
    rx = re.compile("|".join(re.escape(p) for p in pats), re.IGNORECASE)

    matched = []
    cast_counter = Counter()
    for unit in units:
        cast_keys = list((unit.get("main_cast_arcs") or {}).keys())
        blob = "\n".join([
            unit.get("unit_title") or "",
            unit.get("overview") or "",
            "\n".join(unit.get("turning_points") or []),
            "\n".join(cast_keys),
            "\n".join((unit.get("main_cast_arcs") or {}).values()),
        ])
        count = len(rx.findall(blob))
        if count:
            matched.append((count, unit))
            for c in cast_keys:
                cast_counter[c] += 1
    matched.sort(key=lambda item: (-item[0], item[1].get("timeline_order") or 0, item[1]["unit_id"]))

    keys: list[str] = []
    seen: set[str] = set()
    for k in cfg.get("keys") or []:
        add_key(keys, seen, k)
    for field in ("name_cn", "name_en"):
        for part in re.split(r"\s*/\s*", cfg.get(field) or ""):
            add_key(keys, seen, part)
    if not keys:
        add_key(keys, seen, cfg.get("title"))
    if not keys:
        keys = [cfg.get("title") or cfg["id"]]

    header = f"{GAME_LABEL}设定｜{cfg.get('title') or cfg.get('name_cn')}"
    fields = [("概述", cfg.get("gloss") or "")]
    if matched:
        nodes = [shorten(u.get("unit_title") or u["unit_id"], 14) for _, u in matched[:4]]
        fields.append(("关联剧情", f"涉及{len(matched)}单元；主要节点：{'、'.join(nodes)}"))
        top_cast = [shorten(name, 12) for name, _ in cast_counter.most_common(6)]
        if top_cast:
            fields.append(("关键角色", "、".join(top_cast)))
        snippet = find_lore_snippet(matched[0][1], rx)
        if snippet:
            fields.append(("剧情摘录", shorten(snippet, 120)))
    content = fit_fields(header, fields, MAX_CONTENT_TARGET)
    if len(content) < MIN_CONTENT_TARGET:
        content = fit_fields(header, fields, MAX_CONTENT_TARGET)
    return keys, content


def build_all():
    units = load_units()
    units_by_id = {u["unit_id"]: u for u in units}
    manifest = load_json(DATA_IR / GAME / "manifest.json")
    manifest_by_unit = {m["unit_id"]: m for m in manifest}
    bilingual_map = load_json(DATA_IR / GAME / "bilingual_speaker_map.json")
    dossiers = load_dossiers()

    entries = []
    trigger_chars = []
    trigger_arcs = []
    trigger_lore = []
    uid = 0

    # 1) 角色：全部 239 名 Tier 1（按台词量排序，稳定输出）
    dossiers_sorted = sorted(
        dossiers,
        key=lambda row: (-(row[2].get("total_dialogue_turns") or 0), row[0]),
    )
    for dir_name, dossier, profile in dossiers_sorted:
        name_cn = clean_ws(dossier.get("name_cn") or profile.get("name_cn") or dir_name)
        name_en = clean_ws(profile.get("name_en") or "")
        if name_en.lower() in ("none", "null"):
            name_en = ""
        if not name_en:
            bm = bilingual_map.get(name_cn) or {}
            name_en = clean_ws(bm.get("top_en") or "")
        keys = build_character_keys(name_cn, name_en, profile, bilingual_map)
        content = build_character_content(name_cn, name_en, dossier, profile, units, units_by_id)
        comment = f"[角色] {name_cn} / {name_en}" if name_en and name_en != name_cn else f"[角色] {name_cn}"
        extra = {"name_cn": name_cn, "name_en": name_en or None}
        entries.append(make_entry(uid, keys, comment, content, 200, f"{GAME}-character", extra))
        trigger_chars.append({
            "name_cn": name_cn,
            "name_en": name_en,
            "keys": keys,
            "uid": uid,
        })
        uid += 1

    # 2) 章节/活动/支线：全部 91 单元
    arc_units = [u for u in units if u.get("category") in ("main", "event", "side")]
    arc_units.sort(key=lambda u: (u.get("timeline_order") or 0, u["unit_id"]))
    for unit in arc_units:
        manifest_item = manifest_by_unit.get(unit["unit_id"], {})
        content, category, title_cn, title_en = build_arc_entry(uid, unit, manifest_item)
        keys = build_arc_keys(unit["unit_id"], title_cn, title_en)
        if title_en and title_en != title_cn:
            comment = f"[{COMMENT_PREFIX.get(category, '章节')}] {title_cn} / {title_en}"
        else:
            comment = f"[{COMMENT_PREFIX.get(category, '章节')}] {title_cn}"
        extra = {
            "unit_id": unit["unit_id"],
            "category": category,
            "timeline_order": unit.get("timeline_order"),
            "title_cn": title_cn,
            "title_en": title_en or None,
        }
        entries.append(make_entry(uid, keys, comment, content, 300, f"{GAME}-arc", extra))
        trigger_arcs.append({
            "unit_id": unit["unit_id"],
            "title_cn": title_cn,
            "title_en": title_en or None,
            "category": category,
            "keys": keys,
            "uid": uid,
        })
        uid += 1

    # 3) 阵营与核心设定：保留并增强原有 11 条
    for cfg in LORE_CONFIGS:
        keys, content = build_lore_entry(uid, cfg, units)
        comment = f"[阵营/设定] {cfg.get('title') or cfg.get('name_cn')}"
        extra = {"lore_id": cfg["id"], "name_cn": cfg.get("name_cn"), "name_en": cfg.get("name_en")}
        entries.append(make_entry(uid, keys, comment, content, 100, f"{GAME}-lore", extra))
        trigger_lore.append({
            "name_cn": cfg.get("name_cn"),
            "name_en": cfg.get("name_en"),
            "keys": keys,
            "uid": uid,
        })
        uid += 1

    worldbook = {"entries": {str(e["uid"]): e for e in entries}}
    trigger_map = {
        "game": GAME,
        "entry_count": len(entries),
        "characters": trigger_chars,
        "arcs": trigger_arcs,
        "lore": trigger_lore,
    }
    return worldbook, trigger_map


def json_stats(obj):
    filesize = len(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")) + 1
    entries = list(obj["entries"].values())
    lengths = [len(e["content"]) for e in entries]
    n = len(lengths)
    groups = Counter(e.get("group") for e in entries)
    return {
        "entry_count": n,
        "filesize_bytes": filesize,
        "min": min(lengths) if lengths else 0,
        "avg": (sum(lengths) / n) if n else 0.0,
        "max": max(lengths) if lengths else 0,
        "over_550": sum(1 for x in lengths if x > MAX_CONTENT_TARGET),
        "over_600": sum(1 for x in lengths if x > MAX_CONTENT_HARD),
        "under_200": sum(1 for x in lengths if x < MIN_CONTENT_TARGET),
        "groups": dict(sorted(groups.items())),
    }


def cmd_execute():
    print("=== 升级 GFL1 世界书与双语触发词表（V2 叙事版） ===")
    wb, trigger_map = build_all()
    write_json(WB_PATH, wb)
    write_json(TRIGGER_PATH, trigger_map)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(WB_PATH, OUT_WB_PATH)
    shutil.copyfile(TRIGGER_PATH, OUT_TRIGGER_PATH)
    stats = json_stats(wb)
    print(f"已写入: {WB_PATH.relative_to(WORKSPACE)} ({stats['filesize_bytes']:,} B)")
    print(f"已写入: {TRIGGER_PATH.relative_to(WORKSPACE)}")
    print(f"已交付: {OUT_WB_PATH.relative_to(WORKSPACE)}")
    print(f"已交付: {OUT_TRIGGER_PATH.relative_to(WORKSPACE)}")
    print(f"条目数: {stats['entry_count']} | 分组: {stats['groups']}")
    print(
        f"content 长度: min={stats['min']} avg={stats['avg']:.1f} max={stats['max']} "
        f"| >550={stats['over_550']} | >600={stats['over_600']} | <200={stats['under_200']}"
    )
    return 0


def verify_raw_sha(failures):
    print("\n=== 原始 670 个 TXT SHA-256 复核 ===")
    if not RAW_SHA_MANIFEST.exists():
        failures.append("raw_manifest_sha256.json 不存在")
        print("  - 清单不存在")
        return
    manifest = load_json(RAW_SHA_MANIFEST)
    files = manifest.get("files") or []
    expected_count = manifest.get("file_count")
    ok = 0
    mismatches = []
    missing = []
    size_mismatch = []
    for rec in files:
        rel = rec.get("rel_path")
        path = WORKSPACE / rel
        if not path.is_file():
            missing.append(rel)
            continue
        h = hashlib.sha256()
        size = 0
        with path.open("rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                h.update(chunk)
        if h.hexdigest() != rec.get("sha256"):
            mismatches.append(rel)
        elif size != rec.get("size_bytes"):
            size_mismatch.append(rel)
        else:
            ok += 1
    actual_txt = sum(1 for p in CORPUS.rglob("*.txt") if p.is_file()) if CORPUS.is_dir() else 0
    print(f"  - 清单文件数: {expected_count} / files 数组: {len(files)}")
    print(f"  - SHA-256 一致: {ok}/{len(files)}")
    print(f"  - 缺失文件: {len(missing)} | 哈希不一致: {len(mismatches)} | 大小不一致: {len(size_mismatch)}")
    print(f"  - 语料目录实际 TXT 总数: {actual_txt}")
    if expected_count != 670 or len(files) != 670:
        failures.append(f"原始语料清单应为 670 条，实际 file_count={expected_count}, files={len(files)}")
    if missing:
        failures.append(f"原始语料缺失 {len(missing)} 个文件")
    if mismatches:
        failures.append(f"原始语料 {len(mismatches)} 个文件 SHA-256 不一致")
    if size_mismatch:
        failures.append(f"原始语料 {len(size_mismatch)} 个文件大小不一致")
    if actual_txt != len(files):
        failures.append(f"语料目录实际 TXT 数 {actual_txt} 与清单 {len(files)} 不一致")


def cmd_verify():
    failures = []
    print("=== 校验 GFL1 世界书 V2 与双语触发词表 ===")
    if not WB_PATH.exists():
        print(f"  - 缺失世界书: {WB_PATH}")
        return 1
    try:
        wb = load_json(WB_PATH)
        trigger_map = load_json(TRIGGER_PATH)
    except Exception as exc:
        print(f"  - JSON 解析失败: {exc}")
        return 1
    if not isinstance(wb, dict) or not isinstance(wb.get("entries"), dict):
        print("  - 顶层缺少 entries 对象")
        return 1

    entries_obj = wb["entries"]
    entries = []
    schema_ok = True
    for outer_key, entry in entries_obj.items():
        if not isinstance(entry, dict):
            failures.append(f"entry {outer_key} 不是对象")
            continue
        missing = [f for f in REQUIRED_ENTRY_FIELDS if f not in entry]
        if missing:
            failures.append(f"entry {outer_key} 缺少字段 {missing}")
            schema_ok = False
        uid = entry.get("uid")
        if not isinstance(uid, int):
            failures.append(f"entry {outer_key} uid 非整数")
            schema_ok = False
        else:
            if str(uid) != str(outer_key):
                failures.append(f"entry {outer_key} uid={uid} 与外层键不一致")
                schema_ok = False
        keys = entry.get("key")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            failures.append(f"entry {outer_key} key 非空校验失败")
            schema_ok = False
        else:
            if len(keys) != len(dict.fromkeys(keys)):
                failures.append(f"entry {outer_key} key 内有重复")
                schema_ok = False
            canonical = {
                entry.get("name_cn"), entry.get("name_en"),
                entry.get("title_cn"), entry.get("title_en"),
                entry.get("unit_id"),
            }
            for k in keys:
                if k in canonical:
                    continue
                if not clean_key_token(k) or k != clean_key_token(k):
                    failures.append(f"entry {outer_key} key 含噪声/非法词: {k!r}")
                    schema_ok = False
        if not isinstance(entry.get("keysecondary"), list):
            failures.append(f"entry {outer_key} keysecondary 非数组")
            schema_ok = False
        if not isinstance(entry.get("comment"), str) or not entry.get("comment", "").strip():
            failures.append(f"entry {outer_key} comment 非法")
            schema_ok = False
        content = entry.get("content")
        if not isinstance(content, str):
            failures.append(f"entry {outer_key} content 非字符串")
            schema_ok = False
        else:
            clen = len(content)
            if clen > MAX_CONTENT_HARD:
                failures.append(f"entry {outer_key} content 超硬上限 {clen} > {MAX_CONTENT_HARD}")
            if clen < MIN_CONTENT_TARGET:
                failures.append(f"entry {outer_key} content 低于目标下限 {clen} < {MIN_CONTENT_TARGET}")
        type_checks = {
            "constant": bool, "selective": bool, "order": int, "position": int,
            "disable": bool, "probability": int, "useProbability": bool,
            "depth": int, "group": str,
        }
        for field, typ in type_checks.items():
            if field in entry and not isinstance(entry[field], typ):
                failures.append(f"entry {outer_key} 字段 {field} 类型错误")
                schema_ok = False
        entries.append(entry)

    uids = [e.get("uid") for e in entries if isinstance(e.get("uid"), int)]
    if sorted(uids) != list(range(len(entries))):
        failures.append("uid 未从 0 连续递增或存在重复")
        schema_ok = False

    stats = json_stats(wb)
    print(f"  - 合法 JSON / entries: {len(entries_obj)} 条")
    print(f"  - Schema 字段/uid/key/类型校验: {'通过' if schema_ok else '失败'}")
    print(
        f"  - content 长度: min={stats['min']} avg={stats['avg']:.1f} max={stats['max']} "
        f"| >550={stats['over_550']} | >600={stats['over_600']} | <200={stats['under_200']}"
    )
    print(f"  - 分组统计: {stats['groups']}")
    if stats["over_600"] > 0:
        failures.append(f"有 {stats['over_600']} 条 content 超过 600 字符硬上限")
    if stats["under_200"] > 0:
        failures.append(f"有 {stats['under_200']} 条 content 少于 200 字符目标下限")

    # 覆盖核验：239 角色 / 91 单元 / 11 设定
    expected_chars = {}
    for dossier_path in sorted(DATA_CHAR.glob("*/arc_dossier.json")):
        d = load_json(dossier_path)
        expected_chars[dossier_path.parent.name] = clean_ws(d.get("name_cn") or dossier_path.parent.name)
    char_entries = [e for e in entries if e.get("group") == "gfl1-character"]
    arc_entries = [e for e in entries if e.get("group") == "gfl1-arc"]
    lore_entries = [e for e in entries if e.get("group") == "gfl1-lore"]
    char_names = {e.get("name_cn") for e in char_entries}
    missing_chars = sorted(set(expected_chars.values()) - char_names)
    print("\n=== 覆盖核验 ===")
    print(f"  - Tier 1 角色: {len(char_entries)}/{len(expected_chars)} 覆盖 | 缺失: {len(missing_chars)}")
    if missing_chars:
        print(f"    缺失角色: {missing_chars[:20]}")
        failures.append(f"角色覆盖缺失 {len(missing_chars)} 名")
    if len(char_entries) != 239:
        failures.append(f"角色词条数应为 239，实际 {len(char_entries)}")

    # 角色 key 含中文名 / 英文名 / merged_aliases
    key_issues = []
    for e in char_entries:
        name_cn = e.get("name_cn") or ""
        name_en = e.get("name_en") or ""
        keys = e.get("key") or []
        if name_cn and name_cn not in keys:
            key_issues.append(f"{name_cn}: 缺少中文规范名")
        if name_en and name_en not in keys:
            key_issues.append(f"{name_cn}: 缺少英文名 {name_en}")
        profile_path = DATA_CHAR / name_cn / "profile_raw.json"
        if profile_path.exists():
            profile = load_json(profile_path)
            for alias in profile.get("merged_aliases") or []:
                tok = clean_key_token(alias)
                if tok and tok not in keys:
                    key_issues.append(f"{name_cn}: 缺少 merged_alias {tok}")
    if key_issues:
        print(f"  - 角色 key 问题: {len(key_issues)} 项，示例: {key_issues[:5]}")
        failures.append(f"角色 key 存在 {len(key_issues)} 项缺失")
    else:
        print("  - 角色 key（中文名/英文名/merged_aliases）: 通过")

    # AR 小队 / 404 小队全员覆盖
    print("\n=== AR 小队 / 404 小队覆盖 ===")
    char_by_name = {e.get("name_cn"): e for e in char_entries}
    for label, roster in (("AR小队", AR_TEAM), ("404小队", SQUAD_404)):
        missing = [n for n in roster if n not in char_by_name]
        print(f"  - {label}（{len(roster)} 人）: {len(roster) - len(missing)}/{len(roster)} 覆盖 | 缺失: {missing}")
        if missing:
            failures.append(f"{label} 缺失成员: {missing}")
        for n in roster:
            if n in char_by_name:
                e = char_by_name[n]
                print(f"      * {n} (uid={e['uid']}, key={e['key']})")

    # 章节覆盖
    units = load_units()
    units_by_id = {u["unit_id"]: u for u in units}
    arc_ids = {e.get("unit_id") for e in arc_entries}
    missing_units = sorted(set(units_by_id) - arc_ids)
    cat_counts = Counter(u.get("category") for u in units)
    print(f"\n=== 章节/活动/支线覆盖 ===")
    print(f"  - 单元: {len(arc_entries)}/{len(units)} 覆盖 | 缺失: {len(missing_units)}")
    print(f"  - 分类: main={cat_counts.get('main', 0)} event={cat_counts.get('event', 0)} side={cat_counts.get('side', 0)}")
    if missing_units:
        failures.append(f"章节覆盖缺失 {len(missing_units)} 个单元")
    if len(arc_entries) != 91:
        failures.append(f"章节词条数应为 91，实际 {len(arc_entries)}")
    arc_key_issues = []
    for e in arc_entries:
        uid = e.get("unit_id")
        unit = units_by_id.get(uid)
        if not unit:
            continue
        keys = e.get("key") or []
        if uid not in keys:
            arc_key_issues.append(f"{uid}: 缺少 unit_id")
        if clean_ws(unit.get("unit_title") or "") and clean_ws(unit.get("unit_title")) not in keys:
            arc_key_issues.append(f"{uid}: 缺少中文标题")
        manifest_item = next((m for m in load_json(DATA_IR / GAME / "manifest.json") if m["unit_id"] == uid), {})
        en = clean_ws(manifest_item.get("title_en") or "")
        if en and en.lower() != "none" and en not in keys:
            arc_key_issues.append(f"{uid}: 缺少英文标题 {en}")
    if arc_key_issues:
        print(f"  - 章节 key 问题: {len(arc_key_issues)} 项，示例: {arc_key_issues[:5]}")
        failures.append(f"章节 key 存在 {len(arc_key_issues)} 项缺失")
    else:
        print("  - 章节 key（中文标题/英文标题/unit_id）: 通过")

    # 设定覆盖
    print("\n=== 阵营与核心设定覆盖 ===")
    lore_ids = {e.get("lore_id") for e in lore_entries}
    expected_lore_ids = [c["id"] for c in LORE_CONFIGS]
    missing_lore = [lid for lid in expected_lore_ids if lid not in lore_ids]
    print(f"  - 设定词条: {len(lore_entries)} 条 | 预期核心设定: {len(expected_lore_ids)} 条 | 缺失: {missing_lore}")
    if len(lore_entries) < 11 or missing_lore:
        failures.append(f"核心设定词条不足或缺失: {missing_lore}")

    # 触发词表一致性
    print("\n=== 双语触发词表校验 ===")
    trigger_ok = True
    try:
        if not isinstance(trigger_map, dict) or trigger_map.get("game") != GAME:
            raise ValueError("game 字段不正确")
        if trigger_map.get("entry_count") != len(entries):
            raise ValueError(f"entry_count={trigger_map.get('entry_count')} != 世界书 {len(entries)}")
        listed = trigger_map.get("characters", []) + trigger_map.get("arcs", []) + trigger_map.get("lore", [])
        if len(listed) != trigger_map.get("entry_count"):
            raise ValueError("characters+arcs+lore 数量与 entry_count 不一致")
        entry_by_uid = {e.get("uid"): e for e in entries}
        listed_uids = set()
        for row in listed:
            u = row.get("uid")
            if u not in entry_by_uid:
                raise ValueError(f"触发词表 uid {u} 未在世界书中")
            if u in listed_uids:
                raise ValueError(f"触发词表 uid {u} 重复")
            listed_uids.add(u)
            if row.get("keys") != entry_by_uid[u].get("key"):
                raise ValueError(f"uid {u} keys 与世界书不一致")
        if listed_uids != set(entry_by_uid):
            raise ValueError("触发词表未覆盖全部世界书条目")
        print(
            f"  - 合法 JSON / entry_count={trigger_map.get('entry_count')} "
            f"/ 角色{len(trigger_map.get('characters', []))} 章节{len(trigger_map.get('arcs', []))} 设定{len(trigger_map.get('lore', []))}"
        )
    except Exception as exc:
        trigger_ok = False
        failures.append(f"触发词表校验失败: {exc}")
        print(f"  - 失败: {exc}")
    if trigger_ok:
        print("  - keys 与世界书逐条一致: 通过")

    # 交付副本一致性
    print("\n=== output/worldbook/ 交付校验 ===")
    for src, dst, label in (
        (WB_PATH, OUT_WB_PATH, "worldbook_gfl1.json"),
        (TRIGGER_PATH, OUT_TRIGGER_PATH, "trigger_keys_bilingual.json"),
    ):
        if not dst.exists():
            failures.append(f"交付文件缺失: {dst}")
            print(f"  - 缺失: {dst.relative_to(WORKSPACE)}")
        elif src.read_bytes() != dst.read_bytes():
            failures.append(f"交付文件与源文件不一致: {dst}")
            print(f"  - 不一致: {label}")
        else:
            print(f"  - {label}: 存在且与 data/roleplay/gfl1 字节一致 ({dst.stat().st_size:,} B)")

    verify_raw_sha(failures)

    print("\n=== 校验总结 ===")
    if failures:
        print(f"失败 {len(failures)} 项:")
        for msg in failures:
            print(f"  - {msg}")
        return 1
    print("全部检查项通过。")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="升级 GFL1 世界书与双语触发词表至 V2 叙事版")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--execute", action="store_true", help="生成并交付世界书与触发词表")
    group.add_argument("--verify", action="store_true", help="校验世界书、触发词表、交付副本与原始语料哈希")
    args = parser.parse_args(argv)
    if args.execute:
        return cmd_execute()
    if args.verify:
        return cmd_verify()
    return 1


if __name__ == "__main__":
    sys.exit(main())
