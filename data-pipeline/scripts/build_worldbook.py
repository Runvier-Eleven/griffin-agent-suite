#!/usr/bin/env python3
"""为《少女前线》(gfl1) 与《少女前线2：追放》(gfl2) 分别生成独立的
SillyTavern World Info V2 世界书及双语触发词映射表。

仅依赖 Python 3 标准库；不修改原始语料。

用法：
  python3 scripts/build_worldbook.py --execute
  python3 scripts/build_worldbook.py --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
CORPUS = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"
DATA_IR = WORKSPACE / "data" / "ir"
DATA_CHAR = WORKSPACE / "data" / "characters"
DATA_ROLEPLAY = WORKSPACE / "data" / "roleplay"
RAW_SHA_MANIFEST = DATA_IR / "raw_manifest_sha256.json"

GAMES = ("gfl1", "gfl2")
MAX_CONTENT_LEN = 500
MIN_CONTENT_TARGET = 100
MIN_CONTENT_HARD = 60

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

GAME_LABEL = {
    "gfl1": "少女前线(GFL1)",
    "gfl2": "少女前线2：追放(GFL2)",
}

CATEGORY_LABEL = {
    "main": "主线",
    "event": "活动",
    "side": "支线",
    "other": "其他",
}

COMMENT_PREFIX = {
    "main": "章节",
    "event": "活动",
    "side": "支线",
    "other": "其他",
}

# 过滤掉无意义/过于泛化的“别名”
KEY_STOPWORDS = {
    "未知",
    "未知对象",
    "旁白",
    "少女",
    "少年",
    "女孩",
    "男孩",
    "女人",
    "男人",
    "老者",
    "老人",
    "孩子",
    "声音",
    "她",
    "他",
    "我",
    "你",
    "你们",
    "我们",
    "大家",
    "众人",
    "某人",
    "有人",
}

SPEAKER_BLACKLIST = {
    "未知",
    "未知对象",
    "旁白",
    "系统",
    "系统提示",
    "*系统提示*",
    "？？",
    "？？？",
    "???",
}

# 核心设定/阵营词条配置：patterns 用于 scenes_cn.jsonl 自动统计与关联单元检索。
LORE_CONFIGS = {
    "gfl1": [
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
            "keys": ["404小队", "404", "Squad 404", "404小队"],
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
    ],
    "gfl2": [
        {
            "id": "elmo",
            "name_cn": "艾莫号",
            "name_en": "Elmo",
            "title": "艾莫号 / Elmo",
            "keys": ["艾莫号", "Elmo", "艾莫号基地车"],
            "patterns": ["艾莫号", "Elmo"],
            "gloss": "指挥官与闪电小队等搭乘的移动基地车/陆行舰，是旅途中的指挥、整备与生活据点。",
        },
        {
            "id": "bounty_hunter",
            "name_cn": "赏金猎人",
            "name_en": "Bounty Hunter",
            "title": "赏金猎人 / Bounty Hunter",
            "keys": ["赏金猎人", "Bounty Hunter", "赏金", "赏金委托"],
            "patterns": ["赏金猎人", "Bounty Hunter", "赏金委托"],
            "gloss": "委托制行动者与接受委托的人形队伍在黄区等地的常见身份，靠完成任务与押运换取报酬。",
        },
        {
            "id": "paradeus",
            "name_cn": "帕拉蒂斯",
            "name_en": "Paradeus",
            "title": "帕拉蒂斯 / Paradeus",
            "keys": ["帕拉蒂斯", "Paradeus", "白教", "涅托"],
            "patterns": ["帕拉蒂斯", "Paradeus", "白教", "涅托"],
            "gloss": "延续自前作的神秘敌对势力，涉及涅托、坍塌技术与多方政治阴谋，在GFL2中仍有活动痕迹。",
        },
        {
            "id": "griffin",
            "name_cn": "格里芬",
            "name_en": "Griffin",
            "title": "格里芬 / Griffin",
            "keys": ["格里芬", "Griffin", "G&K", "格里芬与克鲁格"],
            "patterns": ["格里芬", "Griffin", "G&K"],
            "gloss": "前作中的私人军事承包商，在GFL2时代已不复往日，相关人形与遗产仍影响当下局势。",
        },
        {
            "id": "green_zone",
            "name_cn": "绿区",
            "name_en": "Green Zone",
            "title": "绿区 / Green Zone",
            "keys": ["绿区", "Green Zone"],
            "patterns": ["绿区", "Green Zone"],
            "gloss": "相对安全、环境受控并设有正常社会秩序的城区，与黄区、红区形成等级差异。",
        },
        {
            "id": "yellow_zone",
            "name_cn": "黄区",
            "name_en": "Yellow Zone",
            "title": "黄区 / Yellow Zone",
            "keys": ["黄区", "Yellow Zone"],
            "patterns": ["黄区", "Yellow Zone"],
            "gloss": "受坍塌污染影响、秩序薄弱的广大区域，分布着聚落、帮派、委托与大量生骸威胁。",
        },
        {
            "id": "red_zone",
            "name_cn": "红区",
            "name_en": "Red Zone",
            "title": "红区 / Red Zone",
            "keys": ["红区", "Red Zone"],
            "patterns": ["红区", "Red Zone"],
            "gloss": "坍塌辐射极强、极度危险的高污染地带，通常需要特殊防护与高强度火力才能进入。",
        },
        {
            "id": "collapse_radiation",
            "name_cn": "坍塌辐射 / 坍塌液",
            "name_en": "Collapse Radiation / Collapse Fluid",
            "title": "坍塌辐射 / 坍塌液 / Collapse Radiation",
            "keys": ["坍塌辐射", "坍塌液", "坍塌", "坍塌风暴", "Collapse Radiation", "Collapse Fluid"],
            "patterns": ["Collapse Radiation", "Collapse Fluid", "坍塌辐射", "坍塌液", "坍塌风暴", "坍塌"],
            "gloss": "导致生态崩溃、区域分区与生骸异变的核心污染现象，伴随坍塌风暴等极端灾害。",
        },
        {
            "id": "varjager",
            "name_cn": "瓦良格帮",
            "name_en": "Varjager Gang",
            "title": "瓦良格帮 / Varjager",
            "keys": ["瓦良格帮", "瓦良格", "Varjager", "Varjager Gang"],
            "patterns": ["瓦良格帮", "Varjager", "瓦良格"],
            "gloss": "活跃于黄区等地的武装帮派势力，成员复杂、劫掠与冲突频发，是旅途中的常见威胁。",
        },
        {
            "id": "bojum",
            "name_cn": "伯介姆",
            "name_en": "Bojum",
            "title": "伯介姆 / Bojum",
            "keys": ["伯介姆", "Bojum"],
            "patterns": ["伯介姆", "Bojum"],
            "gloss": "坍塌污染环境中出现的巨型/高危异变生物，对队伍与聚落构成严重威胁。",
        },
        {
            "id": "elid",
            "name_cn": "生骸",
            "name_en": "ELID",
            "title": "生骸 / ELID",
            "keys": ["生骸", "ELID", "E.L.I.D", "E.L.I.D."],
            "patterns": ["E\\.L\\.I\\.D\\.?", "ELID", "生骸"],
            "gloss": "E.L.I.D. 即坍塌辐射导致的异变生命体，常成群袭击人类与人形，是野外常见敌人。",
        },
        {
            "id": "frame",
            "name_cn": "素体",
            "name_en": "Doll Frame",
            "title": "素体 / Doll Frame",
            "keys": ["素体", "Doll Frame", "素体框架", "人形素体"],
            "patterns": ["素体", "Doll Frame"],
            "gloss": "战术人形的身体平台与机械躯体，性能、适配性与维护状态影响人形战斗与日常生活。",
        },
        {
            "id": "mind",
            "name_cn": "心智",
            "name_en": "Neural Cloud",
            "title": "心智 / 心智空间 / Neural Cloud",
            "keys": ["心智", "心智空间", "心智云图", "Neural Cloud", "心智体"],
            "patterns": ["心智空间", "心智云图", "Neural Cloud", "心智"],
            "gloss": "人形的意识、记忆与人格核心及其运算空间；心智状态与故障是剧情中的重要议题。",
        },
        {
            "id": "white_zone",
            "name_cn": "白区",
            "name_en": "White Zone",
            "title": "白区 / White Zone",
            "keys": ["白区", "White Zone"],
            "patterns": ["白区", "White Zone"],
            "gloss": "受严格管控的高等级核心区域，象征秩序与权力中心，对普通人而言难以自由进入。",
        },
        {
            "id": "urnc",
            "name_cn": "罗联",
            "name_en": "Union of Rossartrist Nations Coalition",
            "title": "罗联 / Rossartrist Nations Coalition",
            "keys": ["罗联", "URNC", "Rossartrist", "Union of Rossartrist Nations Coalition"],
            "patterns": ["Union of Rossartrist Nations Coalition", "Rossartrist", "URNC", "罗联"],
            "gloss": "GFL2时代的重要政治联合体，推动开拓计划与区域管理，其政策深刻影响各色区域秩序。",
        },
        {
            "id": "contamination_zone",
            "name_cn": "污染区",
            "name_en": "Contamination Zone",
            "title": "污染区 / Contamination Zone",
            "keys": ["污染区", "Contamination Zone", "Contaminated Zone", "污染地带"],
            "patterns": ["污染区", "Contamination Zone", "Contaminated Zone"],
            "gloss": "受坍塌污染侵蚀、需要防护与净化的区域，与绿区、黄区、红区等分区体系相互关联。",
        },
        {
            "id": "purification_zone",
            "name_cn": "净化区",
            "name_en": "Purification Zone",
            "title": "净化区 / Purification Zone",
            "keys": ["净化区", "Purification Zone", "净化行动"],
            "patterns": ["净化区", "Purification Zone"],
            "gloss": "经过净化处理、逐步恢复可居住条件的区域，常被纳入罗联与地方势力的开拓计划。",
        },
        {
            "id": "non_military_admin",
            "name_cn": "非军事力量管理局",
            "name_en": "Non-Military Forces Administration",
            "title": "非军事力量管理局 / Non-Military Forces Administration",
            "keys": [
                "非军事力量管理局",
                "非军事管理局",
                "非军事力量管理",
                "Non-Military Forces Administration",
            ],
            "patterns": ["Non-Military Forces Administration", "非军事力量管理局", "非军事管理局", "非军事力量管理"],
            "gloss": "负责登记、管理与委托民间武装及人形力量的机构，克鲁格等人物与其有所关联。",
        },
        {
            "id": "groza_squad",
            "name_cn": "闪电小队",
            "name_en": "Groza's Team",
            "title": "闪电小队 / Groza's Team",
            "keys": ["闪电小队", "Groza's Team", "Groza Team"],
            "patterns": ["Groza's Team", "Groza Team", "闪电小队"],
            "gloss": "以闪电（Groza）为核心的行动小队，成员包括寇尔芙、美玲、莱娅等，随指挥官搭乘艾莫号。",
        },
    ],
}

# 角色必含检查（gfl1）
GFL1_CORE_CHARACTERS = [
    "格琳娜",
    "指挥官",
    "M4A1",
    "AR15",
    "M4 SOPMOD II",
    "M16A1",
    "RO635",
    "UMP45",
    "UMP9",
    "HK416",
    "G11",
    "AK12",
    "AN94",
    "安洁",
    "帕斯卡",
    "丹德莱",
    "春田",
]


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def clean_ws(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def shorten(text: str, limit: int) -> str:
    text = clean_ws(text)
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip("、，；：,;: ") + "…"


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
    if len(t) < 2:
        return None
    if len(t) > 60:
        return None
    if not has_word(t):
        return None
    if any(x in t for x in ("？？", "??", "██", "■■", "□□", "###", "***")):
        return None
    if t in KEY_STOPWORDS:
        return None
    if t.endswith("的声音") or t.endswith("声音") or "女声" in t or "男声" in t:
        return None
    return t


def add_key(keys: list[str], seen: set[str], raw) -> None:
    t = clean_key_token(raw)
    if not t:
        return
    if t not in seen:
        seen.add(t)
        keys.append(t)


def valid_speaker(spk) -> bool:
    if not isinstance(spk, str):
        return False
    s = clean_ws(spk)
    if not s or s in SPEAKER_BLACKLIST:
        return False
    if len(s) < 2:
        return False
    if not has_word(s):
        return False
    if any(x in s for x in ("？？", "??", "██", "■■", "□□")):
        return False
    return True


def fit_content(parts: list[str], fallback_keys: list[str] | None = None) -> str:
    """拼接紧凑词条内容并保证 100–500 字符（硬下限 60）。"""
    chunks = [p for p in parts if p]
    content = "｜".join(chunks)
    if len(content) > MAX_CONTENT_LEN:
        content = content[: MAX_CONTENT_LEN - 1].rstrip("｜、，；：,;: ") + "…"
    if len(content) < MIN_CONTENT_TARGET:
        content += "；本档案由剧情语料自动统计生成，供角色扮演检索引用。"
    if len(content) < MIN_CONTENT_HARD:
        extra = "、".join((fallback_keys or [])[:8])
        if extra:
            content += f"（触发词：{extra}）"
        else:
            content += "（关键词触发词条）"
    if len(content) > MAX_CONTENT_LEN:
        content = content[: MAX_CONTENT_LEN - 1].rstrip("｜、，；：,;: ") + "…"
    return content


def scan_scenes(game: str, lore_configs: list[dict]):
    """一次扫描 scenes_cn.jsonl，收集小节、单元角色、开篇与设定词频。"""
    scenes_path = DATA_IR / game / "scenes_cn.jsonl"
    unit_sections: dict[str, list[str]] = {}
    unit_section_seen: dict[str, set] = defaultdict(set)
    unit_speakers: dict[str, Counter] = defaultdict(Counter)
    unit_opening: dict[str, str] = {}
    lore_occ: Counter = Counter()
    lore_units: dict[str, Counter] = defaultdict(Counter)

    compiled = []
    for cfg in lore_configs:
        # 长词优先，避免“铁血工造”重复计入“铁血”
        pats = sorted({p for p in cfg["patterns"] if p}, key=len, reverse=True)
        rx = re.compile("|".join(pats), re.IGNORECASE)
        compiled.append((cfg["id"], rx))

    with scenes_path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            scene = json.loads(line)
            uid = scene.get("unit_id")
            if not uid:
                continue
            sec_idx = scene.get("section_index", 0)
            sec_title = clean_ws(scene.get("section_title_raw") or "")
            if sec_idx not in unit_section_seen[uid]:
                unit_section_seen[uid].add(sec_idx)
                unit_sections.setdefault(uid, [])
                if sec_title:
                    unit_sections[uid].append(sec_title)

            turns = scene.get("turns") or []
            texts = []
            for turn in turns:
                text = turn.get("text_raw") or ""
                if text:
                    texts.append(text)
                if turn.get("type") == "dialogue":
                    spk = turn.get("speaker_norm") or turn.get("speaker_resolved")
                    if valid_speaker(spk):
                        unit_speakers[uid][clean_ws(spk)] += 1

            if uid not in unit_opening:
                for turn in turns:
                    if turn.get("is_system_tip"):
                        continue
                    txt = clean_ws(turn.get("text_raw") or "")
                    if len(txt) >= 4 and has_word(txt):
                        unit_opening[uid] = shorten(txt, 60)
                        break

            if texts:
                full_text = "\n".join(texts)
                for lid, rx in compiled:
                    n = len(rx.findall(full_text))
                    if n:
                        lore_occ[lid] += n
                        lore_units[lid][uid] += n

    return {
        "unit_sections": unit_sections,
        "unit_speakers": unit_speakers,
        "unit_opening": unit_opening,
        "lore_occ": lore_occ,
        "lore_units": lore_units,
    }


def select_characters(game: str, index: list[dict]):
    ranked = sorted(
        index,
        key=lambda x: (-(x.get("dialogue_turns") or 0), str(x.get("dir_name", ""))),
    )
    if game == "gfl1":
        return ranked[:120]
    forced = [x for x in index if x.get("forced_doll_profile")]
    forced_dirs = {x["dir_name"] for x in forced}
    non_forced = [x for x in ranked if x["dir_name"] not in forced_dirs]
    need_non_forced = 135 - len(forced)
    selected = forced + non_forced[:need_non_forced]
    return sorted(
        selected,
        key=lambda x: (-(x.get("dialogue_turns") or 0), str(x.get("dir_name", ""))),
    )


def valid_quote(raw: str) -> str | None:
    q = clean_ws(raw)
    if not q:
        return None
    if len(q) < 6 or len(q) > 42:
        return None
    if q[0] in "（(*＊【[【":
        return None
    if not has_word(q):
        return None
    if any(x in q for x in ("？？", "??", "██", "■■")):
        return None
    return q


def build_character_entry(game, item, manifest_by_unit, bilingual_map):
    dir_name = item["dir_name"]
    char_dir = DATA_CHAR / game / dir_name
    profile = load_json(char_dir / "profile_raw.json")
    speeches_path = char_dir / "speeches.jsonl"

    unit_counts = Counter()
    quote_candidates = []
    if speeches_path.exists():
        with speeches_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                sp = json.loads(line)
                uid = sp.get("unit_id")
                if uid:
                    unit_counts[uid] += 1
                if len(quote_candidates) < 40:
                    q = valid_quote(sp.get("utterance_raw") or sp.get("utterance_norm") or "")
                    if q and all(q != old[0] for old in quote_candidates):
                        quote_candidates.append((q, uid))

    quotes = []
    if quote_candidates:
        quotes.append(quote_candidates[0])
        for q, uid in quote_candidates[1:]:
            if uid != quotes[0][1]:
                quotes.append((q, uid))
                break
        if len(quotes) < 2:
            for q, uid in quote_candidates[1:]:
                quotes.append((q, uid))
                break

    name_cn = clean_ws(profile.get("name_cn") or item.get("name_cn") or dir_name)
    name_en = clean_ws(profile.get("name_en") or item.get("name_en") or "")

    keys = []
    seen = set()
    add_key(keys, seen, name_cn)
    add_key(keys, seen, name_en)
    for alias in profile.get("aliases_cn") or []:
        add_key(keys, seen, alias)
    # 英文别名主要由 bilingual_speaker_map 的高频候选与 doll_directory_mapping 提供；
    # 不直接吸收 profile.aliases_en，避免共现噪声（如指挥官别名中混入其他角色名）。
    bm = bilingual_map.get(name_cn) or bilingual_map.get(dir_name) or {}
    cands = bm.get("candidates") or {}
    total = bm.get("total_cooccurrence") or 0
    threshold = max(3, int(total * 0.03)) if total else 3
    for cand, cnt in sorted(cands.items(), key=lambda kv: (-kv[1], kv[0])):
        if total and cnt >= threshold:
            add_key(keys, seen, cand)
        elif not total:
            add_key(keys, seen, cand)

    doll_unit_id = profile.get("doll_unit_id")
    mapping = profile.get("doll_directory_mapping") or ""
    if mapping:
        m = re.search(r"en_title=([^)]+)", mapping)
        if m:
            add_key(keys, seen, m.group(1))
    if profile.get("doll_unit_title_en"):
        add_key(keys, seen, profile.get("doll_unit_title_en"))

    if not keys:
        add_key(keys, seen, dir_name)
    if not keys:
        keys = [dir_name]

    # 主要活跃章节（前 5）
    if unit_counts:
        top_units = [
            uid for uid, _ in sorted(unit_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        ]
    else:
        top_units = list(profile.get("units") or [])[:5]
    unit_titles = []
    for uid in top_units:
        title = manifest_by_unit.get(uid, {}).get("title_cn") or uid
        unit_titles.append(shorten(title, 16))

    # Top 互动对象（前 5）
    interactions = []
    for row in profile.get("top_interlocutors") or []:
        spk = clean_ws(row.get("speaker_norm") or "")
        if not valid_speaker(spk):
            continue
        if spk in (name_cn, name_en, dir_name):
            continue
        if spk not in interactions:
            interactions.append(spk)
        if len(interactions) >= 5:
            break

    aliases_disp = [k for k in keys if k not in (name_cn, name_en) and len(k) <= 16][:3]
    total_turns = profile.get("total_dialogue_turns") or item.get("dialogue_turns") or 0
    unit_count = profile.get("unit_count") or item.get("unit_count") or len(profile.get("units") or [])
    has_personal = bool(profile.get("has_personal_story"))

    parts = [
        f"{GAME_LABEL[game]}角色",
        f"{name_cn} / {name_en}" if name_en and name_en != name_cn else name_cn,
    ]
    if game == "gfl2":
        if has_personal:
            parts.append(f"个人剧情：有（{doll_unit_id or '个人剧情'}）")
        else:
            parts.append("个人剧情：无")
    else:
        parts.append("个人剧情：有" if has_personal else "个人剧情：无")
    if aliases_disp:
        parts.append("别名：" + "、".join(aliases_disp))
    parts.append(f"台词{total_turns}句·出场{unit_count}单元")
    if unit_titles:
        parts.append("活跃：" + "、".join(unit_titles))
    if interactions:
        parts.append("常同场：" + "、".join(interactions))
    if quotes:
        parts.append("原话：" + "".join(f"「{q}」" for q, _ in quotes))

    content = fit_content(parts, keys)
    comment = f"[角色] {name_cn} / {name_en}" if name_en and name_en != name_cn else f"[角色] {name_cn}"

    extra = {}
    if game == "gfl2" and doll_unit_id:
        extra["doll_unit_id"] = doll_unit_id
    if has_personal and profile.get("personal_story_unit_ids"):
        extra["personal_story_unit_ids"] = profile["personal_story_unit_ids"]

    meta = {
        "name_cn": name_cn,
        "name_en": name_en,
    }
    return keys, comment, content, meta, extra


def build_arc_keys(item):
    title_cn = clean_ws(item.get("title_cn") or "")
    title_en = clean_ws(item.get("title_en") or "")
    unit_id = clean_ws(item.get("unit_id") or "")
    keys = []
    seen = set()
    add_key(keys, seen, title_cn)
    add_key(keys, seen, title_en)
    add_key(keys, seen, unit_id)
    if title_cn:
        stripped = re.sub(r"^EP\s*[\d.]+\s*", "", title_cn).strip()
        if stripped and stripped != title_cn:
            add_key(keys, seen, stripped)
        # 冒号后半段也可作为别名（如“第一战役：苏醒”已由 stripped 覆盖）
    if title_en and title_en.lower() != "none":
        stripped_en = re.sub(r"^EP\s*[\d.]+\s*", "", title_en).strip()
        stripped_en = re.sub(r"^Chapter\s+[\d.]+\s*", "", stripped_en, flags=re.I).strip()
        if stripped_en and stripped_en != title_en:
            add_key(keys, seen, stripped_en)
    if not keys:
        keys = [unit_id or title_cn or "未命名单元"]
    return keys


def build_arc_entry(game, item, scan):
    unit_id = item["unit_id"]
    category = item["category"]
    title_cn = clean_ws(item.get("title_cn") or unit_id)
    title_en = clean_ws(item.get("title_en") or "")
    keys = build_arc_keys(item)

    sections = scan["unit_sections"].get(unit_id, [])
    sec_disp = []
    for sec in sections:
        s = shorten(sec, 12)
        if s and s not in sec_disp:
            sec_disp.append(s)
        if len(sec_disp) >= 5:
            break

    chars = []
    for spk, _cnt in sorted(
        scan["unit_speakers"].get(unit_id, Counter()).items(),
        key=lambda kv: (-kv[1], kv[0]),
    ):
        if valid_speaker(spk):
            chars.append(shorten(spk, 10))
        if len(chars) >= 8:
            break

    opening = scan["unit_opening"].get(unit_id, "")
    type_label = CATEGORY_LABEL.get(category, category)
    parts = [
        f"{GAME_LABEL[game]}{type_label}",
        unit_id,
        f"{title_cn} / {title_en}" if title_en and title_en.lower() != "none" and title_en != title_cn else title_cn,
        f"时间线#{item.get('timeline_order')}·{item.get('section_count')}节",
    ]
    if sec_disp:
        parts.append("小节：" + "、".join(sec_disp))
    if chars:
        parts.append("角色Top8：" + "、".join(chars))
    if opening:
        parts.append("开场：" + shorten(opening, 45))
    content = fit_content(parts, keys)

    prefix = COMMENT_PREFIX.get(category, "章节")
    if title_en and title_en.lower() != "none" and title_en != title_cn:
        comment = f"[{prefix}] {title_cn} / {title_en}"
    else:
        comment = f"[{prefix}] {title_cn}"

    extra = {
        "unit_id": unit_id,
        "category": category,
        "timeline_order": item.get("timeline_order"),
    }
    return keys, comment, content, extra


def build_lore_entry(game, cfg, scan, manifest_by_unit):
    lid = cfg["id"]
    occ = scan["lore_occ"].get(lid, 0)
    unit_counts = scan["lore_units"].get(lid, Counter())
    if occ <= 0 or not unit_counts:
        return None

    keys = []
    seen = set()
    for k in cfg.get("keys") or []:
        add_key(keys, seen, k)
    for field in ("name_cn", "name_en"):
        value = cfg.get(field) or ""
        for part in re.split(r"\s*/\s*", value):
            add_key(keys, seen, part)
    if not keys:
        add_key(keys, seen, cfg.get("title"))
    if not keys:
        keys = [cfg["title"]]

    top_units = []
    for uid, _cnt in sorted(unit_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]:
        title = manifest_by_unit.get(uid, {}).get("title_cn") or uid
        top_units.append(f"{shorten(title, 14)}×{unit_counts[uid]}")

    parts = [
        f"{GAME_LABEL[game]}设定",
        cfg.get("title") or cfg.get("name_cn"),
        f"语料出现{occ}次·涉及{len(unit_counts)}单元",
    ]
    if top_units:
        parts.append("关联：" + "、".join(top_units))
    if cfg.get("gloss"):
        parts.append("概述：" + cfg["gloss"])
    content = fit_content(parts, keys)
    comment = f"[阵营/设定] {cfg.get('title') or cfg.get('name_cn')}"
    meta = {
        "name_cn": cfg.get("name_cn"),
        "name_en": cfg.get("name_en"),
    }
    return keys, comment, content, meta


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


def build_game(game: str):
    manifest = load_json(DATA_IR / game / "manifest.json")
    manifest_by_unit = {m["unit_id"]: m for m in manifest}
    index = load_json(DATA_CHAR / game / "_index.json")
    bilingual_map = load_json(DATA_IR / game / "bilingual_speaker_map.json")

    lore_configs = LORE_CONFIGS[game]
    scan = scan_scenes(game, lore_configs)
    selected_chars = select_characters(game, index)

    entries = []
    trigger_chars = []
    trigger_arcs = []
    trigger_lore = []

    uid = 0
    # 1) 角色
    for item in selected_chars:
        keys, comment, content, meta, extra = build_character_entry(
            game, item, manifest_by_unit, bilingual_map
        )
        entries.append(
            make_entry(uid, keys, comment, content, 200, f"{game}-character", extra)
        )
        row = {
            "name_cn": meta["name_cn"],
            "name_en": meta["name_en"],
            "keys": keys,
            "uid": uid,
        }
        if extra.get("doll_unit_id"):
            row["doll_unit_id"] = extra["doll_unit_id"]
        trigger_chars.append(row)
        uid += 1

    # 2) 章节/活动/支线/其他
    if game == "gfl1":
        arc_categories = {"main", "event", "side"}
    else:
        arc_categories = {"main", "event", "other"}
    arc_items = [m for m in manifest if m.get("category") in arc_categories]
    arc_items.sort(key=lambda m: (m.get("timeline_order") or 0, m.get("unit_id") or ""))
    for item in arc_items:
        keys, comment, content, extra = build_arc_entry(game, item, scan)
        entries.append(
            make_entry(uid, keys, comment, content, 300, f"{game}-arc", extra)
        )
        trigger_arcs.append(
            {
                "unit_id": item["unit_id"],
                "title_cn": item.get("title_cn"),
                "title_en": item.get("title_en"),
                "category": item.get("category"),
                "keys": keys,
                "uid": uid,
            }
        )
        uid += 1

    # 3) 阵营与核心设定
    for cfg in lore_configs:
        built = build_lore_entry(game, cfg, scan, manifest_by_unit)
        if not built:
            continue
        keys, comment, content, meta = built
        entries.append(
            make_entry(uid, keys, comment, content, 100, f"{game}-lore")
        )
        trigger_lore.append(
            {
                "name_cn": meta["name_cn"],
                "name_en": meta["name_en"],
                "keys": keys,
                "uid": uid,
            }
        )
        uid += 1

    worldbook = {"entries": {str(e["uid"]): e for e in entries}}
    trigger_map = {
        "game": game,
        "entry_count": len(entries),
        "characters": trigger_chars,
        "arcs": trigger_arcs,
        "lore": trigger_lore,
    }
    return worldbook, trigger_map


def output_paths(game: str):
    base = DATA_ROLEPLAY / game
    return base / f"worldbook_{game}.json", base / f"trigger_keys_bilingual.json"


def json_stats(obj):
    filesize = len(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")) + 1
    entries = list(obj["entries"].values())
    lengths = [len(e["content"]) for e in entries]
    n = len(lengths)
    over = sum(1 for x in lengths if x > MAX_CONTENT_LEN)
    under100 = sum(1 for x in lengths if x < MIN_CONTENT_TARGET)
    under60 = sum(1 for x in lengths if x < MIN_CONTENT_HARD)
    groups = Counter(e.get("group") for e in entries)
    return {
        "entry_count": n,
        "filesize_bytes": filesize,
        "min": min(lengths) if lengths else 0,
        "avg": (sum(lengths) / n) if n else 0.0,
        "max": max(lengths) if lengths else 0,
        "over_500": over,
        "under_100": under100,
        "under_60": under60,
        "groups": dict(sorted(groups.items())),
    }


def cmd_execute():
    print("=== 生成世界书与双语触发词表 ===")
    for game in GAMES:
        wb, trigger_map = build_game(game)
        wb_path, trigger_path = output_paths(game)
        write_json(wb_path, wb)
        write_json(trigger_path, trigger_map)
        stats = json_stats(wb)
        print(f"\n[{game}] 已写入:")
        print(f"  - {wb_path.relative_to(WORKSPACE)} ({stats['filesize_bytes']:,} B)")
        print(f"  - {trigger_path.relative_to(WORKSPACE)}")
        print(f"  条目数: {stats['entry_count']} | 分组: {stats['groups']}")
        print(
            f"  content 长度: min={stats['min']} avg={stats['avg']:.1f} "
            f"max={stats['max']} | 越界(>500)={stats['over_500']} | <100={stats['under_100']}"
        )
    print("\n[execute] 完成。")
    return 0


def verify_worldbook(game: str, failures: list[str]):
    wb_path, trigger_path = output_paths(game)
    print(f"\n=== 校验 {game} 世界书 ===")
    if not wb_path.exists():
        failures.append(f"{game}: 世界书不存在 {wb_path}")
        print(f"  - 缺失文件: {wb_path}")
        return None
    try:
        wb = load_json(wb_path)
    except Exception as exc:
        failures.append(f"{game}: 世界书不是合法 JSON: {exc}")
        print(f"  - JSON 解析失败: {exc}")
        return None
    if not isinstance(wb, dict) or not isinstance(wb.get("entries"), dict):
        failures.append(f"{game}: 顶层缺少 entries 对象")
        print("  - 顶层缺少 entries 对象")
        return None
    entries_obj = wb["entries"]
    entries = []
    seen_uids = set()
    keys_ok = True
    for outer_key, entry in entries_obj.items():
        if not isinstance(entry, dict):
            failures.append(f"{game}: entry {outer_key} 不是对象")
            continue
        missing = [f for f in REQUIRED_ENTRY_FIELDS if f not in entry]
        if missing:
            failures.append(f"{game}: entry {outer_key} 缺少字段 {missing}")
            keys_ok = False
        uid = entry.get("uid")
        if not isinstance(uid, int):
            failures.append(f"{game}: entry {outer_key} uid 非整数")
            keys_ok = False
        else:
            if str(uid) != str(outer_key):
                failures.append(f"{game}: entry {outer_key} uid={uid} 与外层键不一致")
                keys_ok = False
            if uid in seen_uids:
                failures.append(f"{game}: uid={uid} 重复")
                keys_ok = False
            seen_uids.add(uid)
        keys = entry.get("key")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            failures.append(f"{game}: entry {outer_key} key 非空校验失败")
            keys_ok = False
        elif len(keys) != len(dict.fromkeys(keys)):
            failures.append(f"{game}: entry {outer_key} key 内有重复")
            keys_ok = False
        if not isinstance(entry.get("keysecondary"), list):
            failures.append(f"{game}: entry {outer_key} keysecondary 非数组")
            keys_ok = False
        if not isinstance(entry.get("comment"), str) or not entry.get("comment", "").strip():
            failures.append(f"{game}: entry {outer_key} comment 非法")
            keys_ok = False
        if not isinstance(entry.get("content"), str):
            failures.append(f"{game}: entry {outer_key} content 非字符串")
            keys_ok = False
        # 字段类型检查
        type_checks = {
            "constant": bool,
            "selective": bool,
            "order": int,
            "position": int,
            "disable": bool,
            "probability": int,
            "useProbability": bool,
            "depth": int,
            "group": str,
        }
        for field, typ in type_checks.items():
            if field in entry and not isinstance(entry[field], typ):
                failures.append(f"{game}: entry {outer_key} 字段 {field} 类型错误")
                keys_ok = False
        entries.append(entry)

    if seen_uids and seen_uids != set(range(len(seen_uids))):
        failures.append(f"{game}: uid 未从 0 连续递增")
        keys_ok = False

    stats = json_stats(wb)
    print(f"  - 合法 JSON 且含 entries: 是 ({len(entries_obj)} 条)")
    print(f"  - 字段齐全/uid 唯一且与外层键一致/key 非空且去重: {'通过' if keys_ok else '失败'}")
    print(
        f"  - content 长度: min={stats['min']} avg={stats['avg']:.1f} "
        f"max={stats['max']} | >500 越界={stats['over_500']} | <60={stats['under_60']}"
    )
    print(f"  - 分组统计: {stats['groups']}")
    if stats["over_500"] > 0:
        failures.append(f"{game}: 有 {stats['over_500']} 条 content 超过 500 字符")
    if stats["under_60"] > 0:
        failures.append(f"{game}: 有 {stats['under_60']} 条 content 少于 60 字符")

    # 双语触发词表
    print(f"  - 触发词表校验: {trigger_path.relative_to(WORKSPACE)}")
    if not trigger_path.exists():
        failures.append(f"{game}: 触发词表不存在")
    else:
        try:
            tm = load_json(trigger_path)
            if not isinstance(tm, dict) or tm.get("game") != game:
                raise ValueError("game 字段不正确")
            if tm.get("entry_count") != len(entries):
                raise ValueError(f"entry_count={tm.get('entry_count')} != 世界书 {len(entries)}")
            listed = tm.get("characters", []) + tm.get("arcs", []) + tm.get("lore", [])
            if len(listed) != tm.get("entry_count"):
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
                f"    * 合法 JSON / entry_count={tm.get('entry_count')} "
                f"/ 分类: 角色{len(tm.get('characters', []))} 章节{len(tm.get('arcs', []))} 设定{len(tm.get('lore', []))}"
            )
        except Exception as exc:
            failures.append(f"{game}: 触发词表校验失败: {exc}")
            print(f"    * 失败: {exc}")

    return wb


def verify_raw_sha(failures: list[str]):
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

    # 实际保留 TXT 数量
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
    worldbooks = {}
    print("=== 世界书与触发词表校验 ===")
    for game in GAMES:
        worldbooks[game] = verify_worldbook(game, failures)

    # gfl2 69 个 g2-doll-* 覆盖
    if worldbooks.get("gfl2"):
        print("\n=== gfl2 g2-doll-* 覆盖核验 ===")
        manifest2 = load_json(DATA_IR / "gfl2" / "manifest.json")
        doll_ids = sorted(m["unit_id"] for m in manifest2 if m.get("category") == "doll")
        entries = list(worldbooks["gfl2"]["entries"].values())
        covered = {
            e.get("doll_unit_id")
            for e in entries
            if isinstance(e.get("doll_unit_id"), str)
        }
        # 兼容：也接受 comment/content/key 中出现 doll id
        blob_entries = entries
        missing = []
        for did in doll_ids:
            if did in covered:
                continue
            found = False
            for e in blob_entries:
                if did in (e.get("comment") or "") or did in (e.get("content") or "") or did in (e.get("key") or []):
                    found = True
                    break
            if not found:
                missing.append(did)
        print(f"  - manifest category=doll: {len(doll_ids)} 个")
        print(f"  - 世界书覆盖: {len(doll_ids) - len(missing)}/{len(doll_ids)}")
        if missing:
            print(f"  - 未覆盖: {missing}")
            failures.append(f"gfl2 未覆盖 {len(missing)} 个 g2-doll-* 角色")
        else:
            print("  - 结果: 100% 覆盖（69/69）")

    # gfl1 核心角色覆盖
    if worldbooks.get("gfl1"):
        print("\n=== gfl1 核心角色覆盖核验 ===")
        entries = list(worldbooks["gfl1"]["entries"].values())
        char_entries = [e for e in entries if e.get("group") == "gfl1-character"]
        blob = "\n".join(
            (e.get("comment") or "") + "\n" + "\n".join(e.get("key") or [])
            for e in char_entries
        )
        missing = [name for name in GFL1_CORE_CHARACTERS if name not in blob]
        print(f"  - 核心角色必含清单: {len(GFL1_CORE_CHARACTERS)} 个")
        print(f"  - 覆盖: {len(GFL1_CORE_CHARACTERS) - len(missing)}/{len(GFL1_CORE_CHARACTERS)}")
        if missing:
            print(f"  - 未覆盖: {missing}")
            failures.append(f"gfl1 核心角色未覆盖: {missing}")
        else:
            print("  - 结果: 全部覆盖（17/17）")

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
    parser = argparse.ArgumentParser(
        description="生成并校验分库 SillyTavern World Info V2 世界书与双语触发词表"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--execute", action="store_true", help="生成世界书与触发词表")
    group.add_argument("--verify", action="store_true", help="校验生成结果与原始语料哈希")
    args = parser.parse_args(argv)
    if args.execute:
        return cmd_execute()
    if args.verify:
        return cmd_verify()
    return 1


if __name__ == "__main__":
    sys.exit(main())
