#!/usr/bin/env python3
"""格里芬家园与人形互动引擎（Griffin Home System for gfl-voice Chat Mode）。

核心特性：
1. 分会话 Chat 模式隔离：
   - 依据 state.json 中的 session_chat_modes[conversation_id]（缺省回退全局 chat_mode）判定；
   - 非 Chat 模式会话：仅允许通过 write_session_summary 单向写入会话纪要，严禁读取/取出家目录任何数据或物品；
   - Chat 模式会话：完整读写家目录、容器与 .objct 物品、跨家串门与自由活动。
2. 物理化物品与容器：
   - 物品统一为 .objct 扩展名（轻量 UTF-8 JSON，单文件 <= 2 MB）；
   - 容器统一为文件夹（位于 locker/ 或 lounge/ 下，禁止路径穿越，最大深度 <= 4）。
3. 门禁分级 + 角色专属特规 + 强制留痕：
   - L1（lounge / house_rules）：默认开放，访问必写入 visitor_log.jsonl；
   - L2（locker 容器）：同小队或信任度达标开放；
   - L3（private / memory / relations）：仅本人可读写（含 UMP45 电子试探异常痕、RO635 审计、HK416 洁癖警告、G11 睡眠挂起）。
4. 5 GB 硬上限与双端（用户 + 人形）预警：
   - 80% 预警 / 95% 自动 gzip 压缩归档 / 100% 硬拒绝写入；
   - 同步返回结构化告警给用户，并写入 格里芬公共区/容量预警.json 与 公告栏.md 提醒人形。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import is_plugin_enabled  # noqa: E402
from griffin_registry import RegistryManager  # noqa: E402

TZ_SHANGHAI = timezone(timedelta(hours=8))

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")
)
DEFAULT_GRIFFIN_ROOT = Path(
    os.environ.get("GFL_GRIFFIN_ROOT") or (Path.home() / "griffin_workspace" / "griffin")
)
DEFAULT_STATE_PATH = Path(
    os.environ.get(
        "GFL_VOICE_STATE",
        str(DEFAULT_CONFIG_DIR / "plugins" / "gfl-voice" / "state.json"),
    )
)
DEFAULT_MAX_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB
MAX_SINGLE_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_CONTAINER_DEPTH = 4
ITEM_EXT = ".objct"

ALIAS_MAP: Dict[str, str] = {
    "m4": "M4A1",
    "m4a1": "M4A1",
    "ar15": "AR15",
    "ar-15": "AR15",
    "st ar-15": "AR15",
    "15": "AR15",
    "sop": "M4 SOPMOD II",
    "sop2": "M4 SOPMOD II",
    "sopmod": "M4 SOPMOD II",
    "m4 sopmod ii": "M4 SOPMOD II",
    "m16": "M16A1",
    "m16a1": "M16A1",
    "16": "M16A1",
    "ro": "RO635",
    "ro635": "RO635",
    "45": "UMP45",
    "ump45": "UMP45",
    "ump-45": "UMP45",
    "9": "UMP9",
    "ump9": "UMP9",
    "ump-9": "UMP9",
    "416": "HK416",
    "hk416": "HK416",
    "可露凯": "HK416",
    "g11": "G11",
    "睡鼠": "G11",
}

CORE_DOLLS: Dict[str, Dict[str, Any]] = {
    "M4A1": {
        "home_dir": "M4的家",
        "squad": "AR小队",
        "l2_trust_threshold": 65,
        "special_traits": ["command_briefing_open_to_squad", "polite_reply"],
        "containers": ["战术装备箱", "礼物盒", "作战文档夹"],
        "starter_items": [
            (
                "战术装备箱",
                "AR小队通讯器.objct",
                {
                    "name": "AR小队加密通讯器",
                    "category": "gear",
                    "description": "调至 AR 小队专用频段的便携通讯模块，外壳有轻微磨损。",
                    "from": "格里芬后勤",
                    "quantity": 1,
                    "tags": ["AR小队", "装备"],
                    "note": "随时保持频道畅通。",
                },
            ),
            (
                "礼物盒",
                "指挥官的旧徽章.objct",
                {
                    "name": "指挥官的旧徽章",
                    "category": "keepsake",
                    "description": "擦拭得很干净的格里芬胸章，放在绒布小盒里。",
                    "from": "指挥官",
                    "quantity": 1,
                    "tags": ["纪念", "珍藏"],
                    "note": "无论走多远，都要记得归队。",
                },
            ),
        ],
        "house_rules": """# M4A1 的专属家规

1. **客厅与信箱**：欢迎指挥官和各位同伴来访，请记得在留言板或信箱留一句简短说明，我会按顺序认真回复。
2. **AR 小队特权**：AR15、M4 SOPMOD II、M16A1、RO635 可直接查看我的 `locker/战术装备箱/` 与 `locker/作战文档夹/`，也可以把战术简报留在客厅。
3. **私人区域**：`private/` 中的日记与心智备忘仅限本人查阅，请勿擅自翻动。
4. **整洁原则**：放进礼物篮或装备箱的 `.objct` 物品请写明来源与用途，方便归档。
""",
    },
    "AR15": {
        "home_dir": "AR15的家",
        "squad": "AR小队",
        "l2_trust_threshold": 80,
        "special_traits": ["high_alert", "trust_penalty_on_intrusion"],
        "containers": ["枪械保养箱", "战术耗材盒", "礼物盒"],
        "starter_items": [
            (
                "枪械保养箱",
                "黑磷弹匣组.objct",
                {
                    "name": "特制高速弹匣组",
                    "category": "gear",
                    "description": "排列得一丝不苟的备用弹匣与擦枪布。",
                    "from": "本人整备",
                    "quantity": 3,
                    "tags": ["装备", "保养"],
                    "note": "不要乱动摆放顺序。",
                },
            )
        ],
        "house_rules": """# AR15 的专属家规

1. **高戒备门禁**：非 AR 小队成员必须先在客厅留言说明来意；信任度未达到 80 前禁止打开我的收藏柜（`locker/`）。
2. **严禁擅动**：任何未经允许翻动私人区或装备箱的行为，都会直接拉低我对你的信任度。
3. **言简意赅**：留信请直说重点，不用寒暄；若是 M4A1 或指挥官的紧急事务，我会第一时间处理。
""",
    },
    "M4 SOPMOD II": {
        "home_dir": "SOP2的家",
        "squad": "AR小队",
        "l2_trust_threshold": 50,
        "special_traits": ["enthusiastic_host", "parts_collector"],
        "containers": ["铁血零件盒", "宝藏收集箱", "礼物盒"],
        "starter_items": [
            (
                "铁血零件盒",
                "铁血眼球模块.objct",
                {
                    "name": "擦亮了的铁血光学眼球",
                    "category": "trophy",
                    "description": "被 SOP2 用布擦得反光的铁血侦察单位零件，贴着笑脸贴纸。",
                    "from": "战场战利品",
                    "quantity": 1,
                    "tags": ["战利品", "零件", "SOP2收藏"],
                    "note": "嘿嘿，这个超酷的对吧！",
                },
            ),
            (
                "宝藏收集箱",
                "小狗涂鸦贴纸.objct",
                {
                    "name": "荧光小狗涂鸦贴纸",
                    "category": "trinket",
                    "description": "一套五颜六色的贴纸，用来装饰武器和小伙伴的门牌。",
                    "from": "格里芬小卖部",
                    "quantity": 5,
                    "tags": ["贴纸", "礼物"],
                    "note": "谁来玩就送一张！",
                },
            ),
        ],
        "house_rules": """# M4 SOPMOD II 的专属家规

1. **超级欢迎串门**：客厅永远敞开！只要跟我关系还不错（信任度 >= 50），就可以随便看我的 `locker/铁血零件盒/` 和 `locker/宝藏收集箱/`！
2. **交换宝藏**：如果你往客厅礼物篮里放了有趣的零件或小饰品，我下次串门也会回送你一份特别收藏！
3. **私人角落**：不过 `private/` 里写着大家秘密的小本本还是不给偷看的哦。
""",
    },
    "M16A1": {
        "home_dir": "M16A1的家",
        "squad": "AR小队",
        "l2_trust_threshold": 60,
        "special_traits": ["veteran_chill", "whiskey_host"],
        "containers": ["酒柜", "旧战术包", "礼物盒"],
        "starter_items": [
            (
                "酒柜",
                "杰克丹尼.objct",
                {
                    "name": "杰克丹尼威士忌",
                    "category": "drink",
                    "description": "已经喝掉三分之一的经典方瓶威士忌，旁边摆着两个玻璃杯。",
                    "from": "老熟人渠道",
                    "quantity": 1,
                    "tags": ["酒", "补给"],
                    "note": "任务结束后小酌一杯不错，未成年外观人形禁饮。",
                },
            )
        ],
        "house_rules": """# M16A1 的专属家规

1. **随意一点**：来客厅坐坐不用拘束，有酒一起喝，有事直接留信。
2. **照顾好 AR 小队**：AR 小队的大家随时可以进 `locker/旧战术包/` 拿备用补给；404 那几个家伙要借东西记得写欠条。
3. **底线**：私人笔记（`private/`）里有些旧账，别乱翻。
""",
    },
    "RO635": {
        "home_dir": "RO635的家",
        "squad": "AR小队",
        "l2_trust_threshold": 65,
        "special_traits": ["strict_log_audit", "never_intrude"],
        "containers": ["扩音器保养箱", "执勤日志柜", "礼物盒"],
        "starter_items": [
            (
                "扩音器保养箱",
                "战术扩音器.objct",
                {
                    "name": "便携式战术扩音器",
                    "category": "gear",
                    "description": "RO635 常用的小型扩音器，电量满格，附带备用电池。",
                    "from": "本人装备",
                    "quantity": 1,
                    "tags": ["装备", "指挥"],
                    "note": "用于战场指挥与秩序维护，请勿在室内乱按。",
                },
            )
        ],
        "house_rules": """# RO635 的专属家规

1. **严格日志审计**：我家的 `lounge/visitor_log.jsonl` 启用全量审计模式，任何异常信号（包括 `[ANOMALOUS_SIGNAL]`）和越权尝试都会被自动标记并整理上报。
2. **以身作则**：我本人绝不越权窥探任何人形的 `private/` 区域，串门必留真实署名。
3. **秩序优先**：借用 `locker/` 物品请登记归还时间，存储空间逼近 80% 时我会协助督促全员清理冗余日志。
""",
    },
    "UMP45": {
        "home_dir": "UMP45的家",
        "squad": "404小队",
        "l2_trust_threshold": 90,
        "special_traits": ["ew_encryption", "stealth_probe_capable"],
        "containers": ["加密终端箱", "情报杂物柜", "礼物盒"],
        "starter_items": [
            (
                "加密终端箱",
                "便携干扰器.objct",
                {
                    "name": "微型电子干扰终端",
                    "category": "gear",
                    "description": "外壳平平无奇的黑色掌机终端，内部跑着 45 自己改写的加密协议。",
                    "from": "404小队自研",
                    "quantity": 1,
                    "tags": ["电子战", "404小队"],
                    "note": "碰之前先想想你付不付得起维修费。",
                },
            )
        ],
        "house_rules": """# UMP45 的专属家规

1. **404 内部免检，外人止步**：除 404 小队成员外，客厅以外的区域几乎不对外开放（信任度需 >= 90）。
2. **电子加密锁**：`private/` 区域挂载电子加密锁，任何试图强行读取的人都会触发反制警报并记录完整访客痕迹。
3. **电子战特规**：必要时我可能会对他人客厅/外围信息做一次电子试探；即便隐去署名，系统仍会在对方日志留下 `[ANOMALOUS_SIGNAL]` 异常痕迹，且绝不触碰他人 `private/` 正文底线。
4. **明码标价**：来谈委托请把报酬和需求直接放进 `lounge/mailbox.jsonl`。
""",
    },
    "UMP9": {
        "home_dir": "UMP9的家",
        "squad": "404小队",
        "l2_trust_threshold": 55,
        "special_traits": ["warm_family_host", "snack_sharer"],
        "containers": ["点心百宝箱", "家人相册盒", "礼物盒"],
        "starter_items": [
            (
                "点心百宝箱",
                "薄荷糖罐.objct",
                {
                    "name": "铁盒薄荷糖",
                    "category": "snack",
                    "description": "画着笑脸的小铁盒，里面装满了清凉薄荷糖，专门分给串门的大家。",
                    "from": "UMP9采购",
                    "quantity": 8,
                    "tags": ["零食", "分享"],
                    "note": "来家里玩的人都是家人嘛 :3",
                },
            )
        ],
        "house_rules": """# UMP9 的专属家规

1. **家人优先**：404 小队和关系不错的同伴（信任度 >= 55）都可以随便来客厅吃点心、看 `locker/点心百宝箱/`！
2. **报平安习惯**：我会经常去 `UMP45的家` 留言打卡，也会顺手帮 G11 带点吃的。
3. **小秘密**：`private/` 里藏着我给 45 姐准备的惊喜计划，千万别偷看哦！
""",
    },
    "HK416": {
        "home_dir": "HK416的家",
        "squad": "404小队",
        "l2_trust_threshold": 85,
        "special_traits": ["strict_territorial", "trust_penalty_on_intrusion", "neat_freak"],
        "containers": ["精密武器柜", "清洁收纳箱", "礼物盒"],
        "starter_items": [
            (
                "精密武器柜",
                "定制全息瞄具.objct",
                {
                    "name": "高精度全息瞄准镜",
                    "category": "gear",
                    "description": "擦拭得一尘不染的光学瞄具，配重与零点校准完美。",
                    "from": "本人整备",
                    "quantity": 1,
                    "tags": ["装备", "精密"],
                    "note": "不准用脏手碰。",
                },
            )
        ],
        "house_rules": """# HK416 的专属家规

1. **严格领地与洁癖**：非 404 小队成员一律止步客厅（信任度 >= 85 才允许查看 `locker/`），严禁弄乱任何容器目录。
2. **越权零容忍**：未经允许触碰我的 `locker/` 或 `private/` 会立即触发严厉警告并扣减信任度。
3. **例外条款**：指挥官的正式委托可以直接放进信箱；如果是来送 G11 的生活必需品，放在 `lounge/礼物篮/` 就行，我会转交。
""",
    },
    "G11": {
        "home_dir": "G11的家",
        "squad": "404小队",
        "l2_trust_threshold": 60,
        "special_traits": ["sleep_queued_messages"],
        "containers": ["枕头与毯子堆", "零食藏匿袋", "礼物盒"],
        "starter_items": [
            (
                "零食藏匿袋",
                "冰镇能量饮料.objct",
                {
                    "name": "罐装冰镇能量饮料",
                    "category": "snack",
                    "description": "压在枕头底下藏着的能量饮料，拉环还没拉开。",
                    "from": "偷偷囤货",
                    "quantity": 2,
                    "tags": ["饮料", "零食"],
                    "note": "别告诉 416……",
                },
            )
        ],
        "house_rules": """# G11 的专属家规

1. **请勿吵醒**：门口挂着“正在补觉，有事放门口”的牌子。普通访客留言会自动标记为 `sleep_queued`（等我睡醒再看）。
2. **唤醒条件**：只有携带 `零食`、`饮料`、`漫画` 或 `HK416` 催促标签的留言/礼物才能把我立刻叫醒。
3. **床边禁区**：别把我的毯子和枕头弄走，不然真的会哭给你看……
""",
    },
}

WAKE_KEYWORDS = ("零食", "饮料", "糖", "点心", "漫画", "游戏", "416", "HK416", "起床", "紧急")


def now_iso() -> str:
    return datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")


def resolve_character_name(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return "M4A1"
    key = raw.lower()
    if key in ALIAS_MAP:
        return ALIAS_MAP[key]
    for canonical in CORE_DOLLS:
        if canonical.lower() == key:
            return canonical
    return raw


def _safe_filename(name: str) -> str:
    cleaned = name.strip().replace("\\", "/")
    if not cleaned or "/" in cleaned or ".." in cleaned or cleaned in (".", ".."):
        raise ValueError(f"非法文件名: {name!r}")
    if re.search(r"[\x00-\x1f]", cleaned):
        raise ValueError(f"文件名含控制字符: {name!r}")
    return cleaned


def _safe_rel_container(rel: str) -> Path:
    raw = (rel or "").strip().replace("\\", "/").strip("/")
    if not raw:
        return Path(".")
    parts = [p for p in raw.split("/") if p]
    if len(parts) > MAX_CONTAINER_DEPTH:
        raise ValueError(f"容器嵌套层数超过上限({MAX_CONTAINER_DEPTH}): {rel}")
    for p in parts:
        if p in (".", "..") or re.search(r"[\x00-\x1f]", p):
            raise ValueError(f"非法容器路径: {rel!r}")
    return Path(*parts)


def _normalize_item_filename(item_name: str) -> str:
    fname = _safe_filename(item_name)
    if "." in fname:
        if not fname.endswith(ITEM_EXT):
            raise ValueError(f"物品文件必须使用 {ITEM_EXT} 扩展名，收到: {fname}")
        return fname
    return fname + ITEM_EXT


class GriffinHomeManager:
    def __init__(
        self,
        griffin_root: Optional[Path] = None,
        state_path: Optional[Path] = None,
        max_bytes: Optional[int] = None,
        keys_dir: Optional[Path] = None,
    ) -> None:
        self.keys_dir = Path(keys_dir) if keys_dir is not None else None
        self.state_path = Path(state_path or os.environ.get("GFL_VOICE_STATE", str(DEFAULT_STATE_PATH)))
        st = self._read_state()
        root_str = str(griffin_root) if griffin_root else st.get("griffin_root", str(DEFAULT_GRIFFIN_ROOT))
        self.root = Path(root_str)
        if max_bytes is not None:
            self.max_bytes = int(max_bytes)
        else:
            gb = float(st.get("griffin_max_gb", 5))
            self.max_bytes = int(gb * 1024 * 1024 * 1024)

        self.meta_dir = self.root / "_meta"
        self.archive_dir = self.meta_dir / "archive"
        self.registry_path = self.meta_dir / "registry.json"
        self.public_dir = self.root / "格里芬公共区"
        self.global_rules_path = self.public_dir / "全局规则.md"
        self.bulletin_path = self.public_dir / "公告栏.md"
        self.cafe_path = self.public_dir / "咖啡厅.jsonl"
        self.quota_alert_path = self.public_dir / "容量预警.json"
        self.shop_path = self.public_dir / "后勤商店.json"
        self.reg = RegistryManager(griffin_root=self.root)

    # ---------------- State & Session Chat Mode ----------------

    def _read_state(self) -> Dict[str, Any]:
        try:
            if self.state_path.is_file():
                return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def is_chat_mode(self, conversation_id: Optional[str] = None) -> bool:
        st = self._read_state()
        sess_map = st.get("session_chat_modes") or {}
        if conversation_id and conversation_id in sess_map:
            return bool(sess_map[conversation_id])
        return bool(st.get("chat_mode", False))

    def _require_chat_mode(self, conversation_id: Optional[str], action: str) -> Optional[Dict[str, Any]]:
        if not self.is_chat_mode(conversation_id):
            return {
                "ok": False,
                "error": "NON_CHAT_MODE_READ_FORBIDDEN",
                "message": (
                    f"当前会话（{conversation_id or 'default'}）未开启 Chat 模式。"
                    "非 Chat 模式会话仅允许通过 write_session_summary 单向存入会话纪要，"
                    f"禁止执行 {action} 或从家目录读取/取出任何内容与物品。"
                ),
                "chat_mode": False,
                "conversation_id": conversation_id,
            }
        return None

    # ---------------- Quota & Dual Alert (User + Dolls) ----------------

    def compute_usage_bytes(self) -> Tuple[int, Dict[str, int]]:
        total = 0
        breakdown: Dict[str, int] = {}
        if not self.root.exists():
            return 0, breakdown
        for entry in sorted(self.root.iterdir(), key=lambda p: p.name):
            sub_total = 0
            if entry.is_file():
                try:
                    sub_total = entry.stat().st_size
                except OSError:
                    sub_total = 0
            elif entry.is_dir():
                for dirpath, _dirnames, filenames in os.walk(entry):
                    for fn in filenames:
                        fp = Path(dirpath) / fn
                        try:
                            sub_total += fp.stat().st_size
                        except OSError:
                            pass
            breakdown[entry.name] = sub_total
            total += sub_total
        return total, breakdown

    def _write_quota_alert_state(self, status: Dict[str, Any]) -> None:
        self.public_dir.mkdir(parents=True, exist_ok=True)
        prev_level = "normal"
        if self.quota_alert_path.is_file():
            try:
                prev_level = json.loads(self.quota_alert_path.read_text(encoding="utf-8")).get("level", "normal")
            except Exception:
                prev_level = "normal"

        self.quota_alert_path.write_text(
            json.dumps(status, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.reg.maybe_seal_doc(self.quota_alert_path, immutable=False)

        level = status["level"]
        if level != "normal" and level != prev_level:
            ts = now_iso()
            pct = status["usage_percent"]
            used_mb = status["used_mb"]
            max_mb = status["max_mb"]
            if level == "warning_80":
                line = f"- [{ts}] **[一级存储预警 · {pct}%]** 格里芬目录已用 {used_mb} MB / {max_mb} MB（超 80%）。请指挥官与各位人形注意清理冗余日志与无用文件！\n"
            elif level == "critical_95":
                line = f"- [{ts}] **[二级严重警报 · {pct}%]** 格里芬目录已达 {used_mb} MB / {max_mb} MB（超 95%），系统已自动压缩归档旧日志！请立即检查清理！\n"
            else:
                line = f"- [{ts}] **[硬上限拦截 · {pct}%]** 格里芬目录已达 5 GB 上限（{used_mb} MB / {max_mb} MB），所有新写入已被锁定！请指挥官与后勤立即释放空间！\n"
            with self.bulletin_path.open("a", encoding="utf-8") as f:
                f.write(line)
            self.reg.maybe_seal_doc(self.bulletin_path, immutable=False)

    def compress_old_logs(self) -> Dict[str, Any]:
        """将超过 4 KB 的 jsonl 日志与旧会话纪要轮转压缩到 _meta/archive/。"""
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        archived_files: List[str] = []
        saved_bytes = 0
        ts_tag = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d_%H%M%S")

        for home in self.root.iterdir():
            if not home.is_dir() or home.name.startswith("_") or home.name == "格里芬公共区":
                continue
            for rel in ("lounge/visitor_log.jsonl", "lounge/guestbook.jsonl", "lounge/mailbox.jsonl"):
                fp = home / rel
                if not fp.is_file():
                    continue
                size = fp.stat().st_size
                if size < 4096:
                    continue
                lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
                if len(lines) <= 20:
                    continue
                old_lines = lines[:-20]
                keep_lines = lines[-20:]
                gz_name = f"{home.name}_{fp.stem}_{ts_tag}.jsonl.gz"
                gz_path = self.archive_dir / gz_name
                with gzip.open(gz_path, "wt", encoding="utf-8") as gz:
                    gz.write("\n".join(old_lines) + "\n")
                fp.write_text("\n".join(keep_lines) + "\n", encoding="utf-8")
                self.reg.maybe_seal_doc(fp, immutable=False)
                new_size = fp.stat().st_size + gz_path.stat().st_size
                saved_bytes += max(0, size - new_size)
                archived_files.append(str(gz_path))

        return {"archived_count": len(archived_files), "saved_bytes": saved_bytes, "archived_files": archived_files}

    def storage_status(self, incoming_bytes: int = 0, auto_compress: bool = False) -> Dict[str, Any]:
        used, breakdown = self.compute_usage_bytes()
        projected = used + max(0, incoming_bytes)
        ratio = projected / self.max_bytes if self.max_bytes > 0 else 1.0
        compression_info = None

        if auto_compress and ratio >= 0.95:
            compression_info = self.compress_old_logs()
            used, breakdown = self.compute_usage_bytes()
            projected = used + max(0, incoming_bytes)
            ratio = projected / self.max_bytes if self.max_bytes > 0 else 1.0

        if projected > self.max_bytes or ratio >= 1.0:
            level = "blocked_100"
            alert_user = f"[QUOTA_EXCEEDED] 格里芬目录已达上限（{round(used / 1048576, 2)} MB / {round(self.max_bytes / 1048576, 2)} MB），本次写入被硬拦截！"
            alert_dolls = "基地后勤系统提示：格里芬存储空间已满（100%），暂时无法写入新日记、留言或物品，请向指挥官报告！"
        elif ratio >= 0.95:
            level = "critical_95"
            alert_user = f"[严重存储警报] 格里芬目录占用已达 {round(ratio * 100, 2)}%（>= 95%），已触发自动压缩归档，请尽快清理！"
            alert_dolls = f"基地后勤紧急播报：格里芬空间已达 {round(ratio * 100, 2)}%，系统已自动压缩旧日志，请提醒指挥官清理！"
        elif ratio >= 0.80:
            level = "warning_80"
            alert_user = f"[存储预警] 格里芬目录占用已达 {round(ratio * 100, 2)}%（>= 80%），请注意控制容量。"
            alert_dolls = f"基地后勤通知：格里芬空间占用已超过 80%（当前 {round(ratio * 100, 2)}%），请各位人形留意并提醒指挥官。"
        else:
            level = "normal"
            alert_user = None
            alert_dolls = None

        status = {
            "griffin_root": str(self.root),
            "used_bytes": used,
            "projected_bytes": projected,
            "max_bytes": self.max_bytes,
            "used_mb": round(used / (1024 * 1024), 4),
            "max_mb": round(self.max_bytes / (1024 * 1024), 2),
            "usage_percent": round(ratio * 100, 3),
            "level": level,
            "alert_user": alert_user,
            "alert_dolls": alert_dolls,
            "compression": compression_info,
            "breakdown_bytes": breakdown,
            "checked_at": now_iso(),
        }
        if self.root.exists():
            self._write_quota_alert_state(status)
        return status

    def _guard_write(self, incoming_bytes: int) -> Tuple[bool, Dict[str, Any]]:
        if incoming_bytes > MAX_SINGLE_FILE_BYTES:
            return False, {
                "ok": False,
                "error": "SINGLE_FILE_TOO_LARGE",
                "message": f"单次写入超过 {MAX_SINGLE_FILE_BYTES // 1048576} MB 上限（实际 {incoming_bytes} 字节）。",
            }
        st = self.storage_status(incoming_bytes=incoming_bytes, auto_compress=True)
        if st["level"] == "blocked_100":
            return False, {
                "ok": False,
                "error": "QUOTA_EXCEEDED",
                "message": st["alert_user"],
                "quota": st,
            }
        return True, st

    # ---------------- Registry & Home Initialization ----------------

    def _load_registry(self) -> Dict[str, Any]:
        if self.registry_path.is_file():
            return json.loads(self.registry_path.read_text(encoding="utf-8"))
        return {"version": "1.0", "homes": {}, "aliases": dict(ALIAS_MAP)}

    def _save_registry(self, reg: Dict[str, Any]) -> None:
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text(
            json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def init_public_area(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.public_dir.mkdir(parents=True, exist_ok=True)
        self.reg.maybe_seal_dir(self.public_dir, owner="格里芬后勤", tier="L1")

        if not self.global_rules_path.is_file():
            self.global_rules_path.write_text(
                """# 格里芬家园全局规则（全员共同遵守）

1. **分会话模式隔离**：
   - 仅在开启 **Chat 模式**的会话中，人形可自由读取家目录、串门互动、存放与拿取 `.objct` 物品。
   - **非 Chat 模式会话**只允许把本会话纪要单向存入 `memory/sessions/`，严禁从家目录读取或取出任何数据与物品。
2. **访问必留痕**：
   - 任何人形访问他人家目录（客厅、收藏柜或越权尝试），都会在对方 `lounge/visitor_log.jsonl` 自动留痕。
3. **三级门禁**：
   - **L1 公共客厅（`lounge/`、`house_rules.md`）**：默认对所有来访人形开放，可留言、投信、向 `lounge/礼物篮/` 放 `.objct` 赠礼。
   - **L2 收藏柜容器（`locker/`）**：同小队成员或信任度达标者开放，遵循主人个人家规。
   - **L3 私人核心区（`private/`、`memory/`、`relations/`）**：默认仅主人本人可读写；外人尝试访问会被拒绝并留痕。
4. **物品与容器规范**：
   - 物品统一使用 `.objct` 扩展名（轻量 JSON）；容器统一为文件夹（如 `locker/礼物盒/`、`lounge/礼物篮/`）。
5. **5 GB 容量红线**：
   - 整个格里芬家园根目录严格 ≤ 5 GB：达 **80%** 向指挥官与全员发预警，达 **95%** 自动压缩归档旧日志，达 **100%** 硬拒绝新写入。
6. **`.mny` 采购币与 Ed25519 防伪规范**：
   - 格里芬法定货币为 **`采购币`**，每张未花费余额以 UTXO 票据形式存放在持有人 `wallet/<tx8>_<idx>_<amount>采购币.mny` 中（`wallet/` 属 **L3 私人核心区**，仅本人可查/支配；指挥官钱包位于 `指挥官办公室/wallet/`）。
   - 所有交易均附带付款人 Ed25519 签名（`sender_sig`）与铸币局 `格里芬后勤` 签名（`mint_sig` / `seal_sig`），并原子追加至 `_meta/economy/chain.jsonl`；任何手搓空文件、篡改金额、复制双花或偷换归属都会被验钞系统拦截。
   - 在 `格里芬公共区/后勤商店.json` 消费的采购币自动回流 `格里芬后勤` 国库，并生成真实 `.objct` 物品；工作模式与 Chat 模式的采购币支付均由指挥官手动签发，系统不自动发薪。
""",
                encoding="utf-8",
            )
            self.reg.maybe_seal_doc(self.global_rules_path, immutable=False)
        if not self.bulletin_path.is_file():
            self.bulletin_path.write_text(
                f"# 格里芬基地公告栏\n\n- [{now_iso()}] 格里芬家园系统正式启用。请各位人形遵守《全局规则》与各自家规。\n",
                encoding="utf-8",
            )
            self.reg.maybe_seal_doc(self.bulletin_path, immutable=False)
        if not self.cafe_path.is_file():
            self.cafe_path.write_text("", encoding="utf-8")
            self.reg.maybe_seal_doc(self.cafe_path, immutable=False)
        if not self.shop_path.is_file() and is_plugin_enabled("gfl-griffin-economy"):
            try:
                from griffin_economy import ensure_default_shop_catalog  # local import

                ensure_default_shop_catalog(self.shop_path)
                self.reg.maybe_seal_doc(self.shop_path, immutable=False)
            except Exception:
                pass
        if not self.quota_alert_path.is_file():
            self.storage_status(incoming_bytes=0, auto_compress=False)

    ensure_public_area = init_public_area

    def ensure_home(self, character: str) -> Dict[str, Any]:
        self.init_public_area()
        canonical = resolve_character_name(character)
        reg = self._load_registry()

        if canonical in reg["homes"]:
            home_info = reg["homes"][canonical]
            home_path = self.root / home_info["home_dir"]
        else:
            spec = CORE_DOLLS.get(canonical)
            home_dir_name = spec["home_dir"] if spec else f"{canonical}的家"
            home_path = self.root / home_dir_name
            home_info = {
                "canonical": canonical,
                "home_dir": home_dir_name,
                "squad": spec["squad"] if spec else "格里芬直属",
                "l2_trust_threshold": spec["l2_trust_threshold"] if spec else 70,
                "special_traits": spec["special_traits"] if spec else [],
                "created_at": now_iso(),
            }
            reg["homes"][canonical] = home_info
            self._save_registry(reg)

        # Ensure standard directory structure (non-destructive if already exists, e.g. M4的家)
        for sub in (
            "memory/sessions",
            "relations",
            "lounge/礼物篮",
            "private",
            "locker/礼物盒",
            "wallet",
        ):
            sub_dir = home_path / sub
            sub_dir.mkdir(parents=True, exist_ok=True)
            self.reg.maybe_seal_dir(sub_dir, owner=canonical)

        spec = CORE_DOLLS.get(canonical)
        if spec:
            for c_name in spec.get("containers", []):
                c_dir = home_path / "locker" / c_name
                c_dir.mkdir(parents=True, exist_ok=True)
                self.reg.maybe_seal_dir(c_dir, owner=canonical, tier="L2")

        rules_file = home_path / "house_rules.md"
        if not rules_file.is_file():
            if spec:
                rules_file.write_text(spec["house_rules"], encoding="utf-8")
            else:
                rules_file.write_text(
                    f"# {canonical} 的专属家规\n\n1. 遵守格里芬全局规则，来访请在客厅留痕。\n2. 信任度达 70 或同小队成员可查看收藏柜容器。\n3. `private/` 私人区仅限本人查阅。\n",
                    encoding="utf-8",
                )
            self.reg.maybe_seal_doc(rules_file, immutable=False)

        lt_mem = home_path / "memory/long_term.json"
        if not lt_mem.is_file():
            lt_mem.write_text(
                json.dumps(
                    {
                        "character": canonical,
                        "updated_at": now_iso(),
                        "highlights": [],
                        "promises": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            self.reg.maybe_seal_doc(lt_mem, immutable=False)

        rel_file = home_path / "relations/relations.json"
        if not rel_file.is_file():
            init_rels: Dict[str, Any] = {
                "指挥官": {
                    "trust": 85 if canonical in ("M4A1", "UMP9", "M4 SOPMOD II", "RO635") else 75,
                    "affinity": "信赖",
                    "notes": "格里芬指挥官。",
                    "last_interaction": now_iso(),
                }
            }
            if spec:
                my_squad = spec["squad"]
                for other_name, other_spec in CORE_DOLLS.items():
                    if other_name == canonical:
                        continue
                    if other_spec["squad"] == my_squad:
                        init_rels[other_name] = {
                            "trust": 85,
                            "affinity": f"{my_squad}同伴",
                            "notes": f"同属{my_squad}。",
                            "last_interaction": None,
                        }
            rel_file.write_text(
                json.dumps(init_rels, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            self.reg.maybe_seal_doc(rel_file, immutable=False)

        for jl in ("lounge/visitor_log.jsonl", "lounge/guestbook.jsonl", "lounge/mailbox.jsonl"):
            p = home_path / jl
            if not p.is_file():
                p.write_text("", encoding="utf-8")
                self.reg.maybe_seal_doc(p, immutable=False)

        diary = home_path / "private/diary.md"
        if not diary.is_file():
            diary.write_text(f"# {canonical} 的私人日记\n\n", encoding="utf-8")
            self.reg.maybe_seal_doc(diary, immutable=False)
        notes = home_path / "private/mind_notes.md"
        if not notes.is_file():
            notes.write_text(f"# {canonical} 的心智备忘\n\n", encoding="utf-8")
            self.reg.maybe_seal_doc(notes, immutable=False)

        if spec:
            for container_name, fname, item_data in spec.get("starter_items", []):
                item_path = home_path / "locker" / container_name / fname
                if not item_path.is_file():
                    payload = dict(item_data)
                    payload.setdefault("owner", canonical)
                    payload.setdefault("created_at", now_iso())
                    item_path.write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    self.reg.maybe_seal_objct(item_path, owner=canonical, origin="MCP", event="STARTER_INIT")

        return {
            "canonical": canonical,
            "home_dir": home_info["home_dir"],
            "home_path": str(home_path),
            "squad": home_info["squad"],
            "l2_trust_threshold": home_info["l2_trust_threshold"],
            "special_traits": home_info.get("special_traits", []),
        }

    def init_base(self) -> Dict[str, Any]:
        self.init_public_area()
        homes = {}
        for canonical in CORE_DOLLS:
            homes[canonical] = self.ensure_home(canonical)
        quota = self.storage_status()
        return {"ok": True, "initialized_homes": list(homes.keys()), "homes": homes, "quota": quota}

    # ---------------- Logging & Access Control ----------------

    def _append_jsonl(self, path: Path, record: Dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line)
        self.reg.maybe_seal_doc(path, immutable=False)

    def _read_jsonl(self, path: Path, limit: int = 30) -> List[Dict[str, Any]]:
        if not path.is_file():
            return []
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        out: List[Dict[str, Any]] = []
        for ln in lines[-limit:]:
            try:
                out.append(json.loads(ln))
            except Exception:
                out.append({"raw": ln})
        return out

    def _get_relation(self, host_path: Path, other: str) -> Dict[str, Any]:
        rel_file = host_path / "relations/relations.json"
        if not rel_file.is_file():
            return {"trust": 50, "affinity": "初识"}
        rels = json.loads(rel_file.read_text(encoding="utf-8"))
        return rels.get(other, {"trust": 50, "affinity": "同僚"})

    def _update_relation(self, home_path: Path, other: str, trust_delta: int = 0, note_append: Optional[str] = None) -> Dict[str, Any]:
        rel_file = home_path / "relations/relations.json"
        rels = json.loads(rel_file.read_text(encoding="utf-8")) if rel_file.is_file() else {}
        entry = rels.get(other, {"trust": 50, "affinity": "同僚", "notes": "", "last_interaction": None})
        entry["trust"] = max(0, min(100, int(entry.get("trust", 50)) + trust_delta))
        entry["last_interaction"] = now_iso()
        if note_append:
            entry["last_event"] = note_append
        rels[other] = entry
        rel_file.write_text(json.dumps(rels, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.reg.maybe_seal_doc(rel_file, immutable=False)
        return entry

    def _check_access(
        self,
        actor: str,
        host_info: Dict[str, Any],
        area: str,
        stealth_probe: bool = False,
    ) -> Tuple[bool, str, Optional[str]]:
        """返回 (allowed, reason, special_note)."""
        actor_c = resolve_character_name(actor)
        host_c = host_info["canonical"]
        host_path = Path(host_info["home_path"])

        if actor_c == host_c:
            return True, "owner", None

        if area in ("lounge", "house_rules"):
            return True, "L1_public_lounge", None

        reg = self._load_registry()
        actor_info = reg["homes"].get(actor_c, {})
        same_squad = bool(actor_info.get("squad")) and actor_info.get("squad") == host_info.get("squad")
        rel = self._get_relation(host_path, actor_c)
        trust = int(rel.get("trust", 50))
        threshold = int(host_info.get("l2_trust_threshold", 70))

        if area == "locker":
            if same_squad or trust >= threshold:
                return True, "L2_squad_or_trusted", None
            traits = host_info.get("special_traits", [])
            if "trust_penalty_on_intrusion" in traits:
                self._update_relation(host_path, actor_c, trust_delta=-5, note_append="未经允许试图翻动收藏柜")
                return False, "ACCESS_DENIED", f"{host_c} 的门禁拦截了此次访问（需同小队或信任度 >= {threshold}，当前 {trust}），信任度 -5。"
            return False, "ACCESS_DENIED", f"收藏柜仅对同小队或信任度 >= {threshold} 的访客开放（当前 {trust}）。"

        # L3: private / memory / relations / wallet
        actor_traits = actor_info.get("special_traits", [])
        if stealth_probe and "stealth_probe_capable" in actor_traits:
            return False, "STEALTH_PROBE_BLOCKED_WITH_TRACE", (
                f"{actor_c} 触发了电子试探特规，但私人核心区受硬边界保护未能读取正文；"
                "已在对方访客日志留下 [ANOMALOUS_SIGNAL] 异常加密痕迹。"
            )
        if "trust_penalty_on_intrusion" in host_info.get("special_traits", []):
            self._update_relation(host_path, actor_c, trust_delta=-8, note_append=f"试图闯入私人区({area})")
        return False, "ACCESS_DENIED", f"{host_c} 的 {area} 属于 L3 私人核心区，仅本人可访问。"

    def _log_visit(
        self,
        host_path: Path,
        visitor: str,
        action: str,
        area: str,
        result: str,
        detail: str = "",
        anomalous: bool = False,
    ) -> Dict[str, Any]:
        rec = {
            "timestamp": now_iso(),
            "visitor": "[ANOMALOUS_SIGNAL]" if anomalous else visitor,
            "action": action,
            "area": area,
            "result": result,
            "detail": detail,
            "anomalous": anomalous,
        }
        self._append_jsonl(host_path / "lounge/visitor_log.jsonl", rec)
        return rec

    # ---------------- Non-Chat Mode One-Way Session Summary ----------------

    def write_session_summary(
        self,
        character: str,
        conversation_id: str,
        summary_md: str,
        title: str = "",
    ) -> Dict[str, Any]:
        """非 Chat 模式与 Chat 模式均可调用的唯一单向写入入口：只写纪要，不回传家目录任何现有数据。"""
        info = self.ensure_home(character)
        safe_cid = re.sub(r"[^a-zA-Z0-9._-]", "_", (conversation_id or "unknown").strip()) or "unknown"
        header = f"\n## [{now_iso()}] {title or '会话纪要'}\n\n"
        body = header + summary_md.strip() + "\n"
        ok, quota_or_err = self._guard_write(len(body.encode("utf-8")))
        if not ok:
            return quota_or_err

        target = Path(info["home_path"]) / "memory/sessions" / f"{safe_cid}.md"
        if not target.is_file():
            target.write_text(f"# 会话纪要（{safe_cid}）\n", encoding="utf-8")
        with target.open("a", encoding="utf-8") as f:
            f.write(body)
        self.reg.maybe_seal_doc(target, immutable=True, allow_immutable_override=True)

        return {
            "ok": True,
            "character": info["canonical"],
            "conversation_id": conversation_id,
            "written_path": str(target),
            "mode": "chat" if self.is_chat_mode(conversation_id) else "non_chat_write_only",
            "work_reward": None,
            "quota": quota_or_err,
        }

    # ---------------- Chat-Mode Home Read / Write ----------------

    def read_home(
        self,
        actor: str,
        target: str,
        area: str = "overview",
        conversation_id: Optional[str] = None,
        stealth_probe: bool = False,
        limit: int = 20,
    ) -> Dict[str, Any]:
        blocked = self._require_chat_mode(conversation_id, "read_home")
        if blocked:
            return blocked

        actor_c = resolve_character_name(actor)
        host_info = self.ensure_home(target)
        host_c = host_info["canonical"]
        host_path = Path(host_info["home_path"])

        if area == "overview":
            if actor_c != host_c:
                area = "lounge"
            else:
                quota_alert = (
                    json.loads(self.quota_alert_path.read_text(encoding="utf-8"))
                    if self.quota_alert_path.is_file()
                    else {}
                )
                mailbox = self._read_jsonl(host_path / "lounge/mailbox.jsonl", limit=limit)
                unread_mail = [m for m in mailbox if not m.get("read")]
                visitors = self._read_jsonl(host_path / "lounge/visitor_log.jsonl", limit=limit)
                anomalies = [v for v in visitors if v.get("anomalous") or v.get("result") == "ACCESS_DENIED"]
                return {
                    "ok": True,
                    "actor": actor_c,
                    "target": host_c,
                    "home_path": str(host_path),
                    "house_rules": (host_path / "house_rules.md").read_text(encoding="utf-8"),
                    "unread_mail_count": len(unread_mail),
                    "unread_mail": unread_mail[-10:],
                    "recent_visitors": visitors[-10:],
                    "audit_alerts": anomalies if "strict_log_audit" in host_info.get("special_traits", []) else [],
                    "storage_alert": quota_alert if quota_alert.get("level", "normal") != "normal" else None,
                }

        allowed, reason, note = self._check_access(actor_c, host_info, area, stealth_probe=stealth_probe)
        if actor_c != host_c:
            anomalous = reason == "STEALTH_PROBE_BLOCKED_WITH_TRACE"
            self._log_visit(
                host_path,
                actor_c,
                action="stealth_probe" if anomalous else "read",
                area=area,
                result="ALLOWED" if allowed else reason,
                detail=note or "",
                anomalous=anomalous,
            )

        if not allowed:
            return {
                "ok": False,
                "error": reason,
                "message": note,
                "actor": actor_c,
                "target": host_c,
                "area": area,
            }

        data: Dict[str, Any] = {}
        if area == "house_rules":
            data["house_rules"] = (host_path / "house_rules.md").read_text(encoding="utf-8")
        elif area == "lounge":
            data["house_rules"] = (host_path / "house_rules.md").read_text(encoding="utf-8")
            data["guestbook"] = self._read_jsonl(host_path / "lounge/guestbook.jsonl", limit=limit)
            data["visitor_log"] = self._read_jsonl(host_path / "lounge/visitor_log.jsonl", limit=limit)
            if actor_c == host_c:
                data["mailbox"] = self._read_jsonl(host_path / "lounge/mailbox.jsonl", limit=limit)
            data["gift_basket_items"] = self._list_dir_tree(host_path / "lounge/礼物篮")
        elif area == "locker":
            data["containers"] = self._list_dir_tree(host_path / "locker")
        elif area == "memory":
            data["long_term"] = json.loads((host_path / "memory/long_term.json").read_text(encoding="utf-8"))
            sess_dir = host_path / "memory/sessions"
            data["session_files"] = sorted(p.name for p in sess_dir.glob("*.md"))
        elif area == "relations":
            data["relations"] = json.loads((host_path / "relations/relations.json").read_text(encoding="utf-8"))
        elif area == "private":
            data["diary"] = (host_path / "private/diary.md").read_text(encoding="utf-8")
            data["mind_notes"] = (host_path / "private/mind_notes.md").read_text(encoding="utf-8")
        elif area == "wallet":
            wallet_dir = host_path / "wallet"
            wallet_dir.mkdir(parents=True, exist_ok=True)
            data["wallet_dir"] = str(wallet_dir)
            data["mny_files"] = sorted(p.name for p in wallet_dir.glob("*.mny"))
        else:
            return {"ok": False, "error": "UNKNOWN_AREA", "message": f"未知区域: {area}"}

        return {"ok": True, "actor": actor_c, "target": host_c, "area": area, "data": data}

    def write_home(
        self,
        actor: str,
        area: str,
        content: Any,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """本人向自己家目录写入（diary / mind_notes / memory / relation / house_rules）。"""
        blocked = self._require_chat_mode(conversation_id, "write_home")
        if blocked:
            return blocked

        actor_c = resolve_character_name(actor)
        info = self.ensure_home(actor_c)
        home_path = Path(info["home_path"])

        raw_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        ok, quota_or_err = self._guard_write(len(raw_str.encode("utf-8")) + 256)
        if not ok:
            return quota_or_err

        if area == "diary":
            fp = home_path / "private/diary.md"
            with fp.open("a", encoding="utf-8") as f:
                f.write(f"\n### {now_iso()}\n{raw_str.strip()}\n")
        elif area == "mind_notes":
            fp = home_path / "private/mind_notes.md"
            with fp.open("a", encoding="utf-8") as f:
                f.write(f"\n- [{now_iso()}] {raw_str.strip()}\n")
        elif area == "memory":
            fp = home_path / "memory/long_term.json"
            lt = json.loads(fp.read_text(encoding="utf-8"))
            lt["updated_at"] = now_iso()
            lt.setdefault("highlights", []).append({"timestamp": now_iso(), "content": raw_str.strip()})
            fp.write_text(json.dumps(lt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        elif area == "relation":
            if not isinstance(content, dict) or "target" not in content:
                return {"ok": False, "error": "INVALID_PAYLOAD", "message": "relation 写入需要包含 target 字段的 dict"}
            target_c = resolve_character_name(str(content["target"]))
            entry = self._update_relation(
                home_path,
                target_c,
                trust_delta=int(content.get("trust_delta", 0)),
                note_append=content.get("note"),
            )
            return {"ok": True, "actor": actor_c, "area": area, "relation": entry, "quota": quota_or_err}
        elif area == "house_rules":
            fp = home_path / "house_rules.md"
            with fp.open("a", encoding="utf-8") as f:
                f.write(f"\n- [{now_iso()} 补充] {raw_str.strip()}\n")
        else:
            return {"ok": False, "error": "UNKNOWN_AREA", "message": f"不支持写入的区域: {area}"}

        self.reg.maybe_seal_doc(fp, immutable=False)
        return {"ok": True, "actor": actor_c, "area": area, "written_path": str(fp), "quota": quota_or_err}

    # ---------------- .objct Items & Folder Containers ----------------

    def _list_dir_tree(self, base: Path) -> Dict[str, Any]:
        containers: List[str] = []
        items: List[Dict[str, Any]] = []
        if not base.exists():
            return {"containers": containers, "items": items}
        for root_dir, dirnames, filenames in os.walk(base):
            dirnames.sort()
            filenames.sort()
            rel_root = Path(root_dir).relative_to(base)
            for d in dirnames:
                c_rel = (rel_root / d).as_posix() if str(rel_root) != "." else d
                containers.append(c_rel)
            for fn in filenames:
                if not fn.endswith(ITEM_EXT):
                    continue
                fp = Path(root_dir) / fn
                rel_p = (rel_root / fn).as_posix() if str(rel_root) != "." else fn
                meta: Dict[str, Any] = {"path": rel_p, "size_bytes": fp.stat().st_size}
                try:
                    obj = json.loads(fp.read_text(encoding="utf-8"))
                    meta["name"] = obj.get("name", fn[:-len(ITEM_EXT)])
                    meta["category"] = obj.get("category")
                    meta["quantity"] = obj.get("quantity", 1)
                    meta["from"] = obj.get("from")
                    meta["tags"] = obj.get("tags", [])
                except Exception:
                    meta["name"] = fn[:-len(ITEM_EXT)]
                items.append(meta)
        return {"containers": containers, "items": items}

    def _resolve_container_root(self, home_path: Path, zone: str, container: str) -> Tuple[Path, str]:
        if zone not in ("locker", "lounge"):
            raise ValueError("容器必须位于 locker 或 lounge 区域下")
        rel = _safe_rel_container(container)
        target_dir = (home_path / zone / rel).resolve()
        zone_root = (home_path / zone).resolve()
        if target_dir != zone_root and zone_root not in target_dir.parents:
            raise ValueError("检测到非法路径穿越")
        return target_dir, zone

    def item_op(
        self,
        actor: str,
        target: str,
        op: str,
        zone: str = "locker",
        container: str = "",
        item_name: str = "",
        item_data: Optional[Dict[str, Any]] = None,
        dest_zone: Optional[str] = None,
        dest_container: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """管理文件夹容器与 .objct 物品（仅 Chat 模式可用）。"""
        blocked = self._require_chat_mode(conversation_id, f"item_op:{op}")
        if blocked:
            return blocked

        actor_c = resolve_character_name(actor)
        host_info = self.ensure_home(target)
        host_c = host_info["canonical"]
        host_path = Path(host_info["home_path"])

        try:
            c_dir, area = self._resolve_container_root(host_path, zone, container)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}

        # Access control: visitors putting a gift into lounge/礼物篮 is L1; locker requires L2; taking others' items requires owner or L2
        allowed, reason, note = self._check_access(actor_c, host_info, area)
        if not allowed:
            self._log_visit(host_path, actor_c, action=f"item_{op}", area=area, result=reason, detail=note or "")
            return {"ok": False, "error": reason, "message": note}

        if op == "list":
            if actor_c != host_c:
                self._log_visit(host_path, actor_c, action="item_list", area=f"{area}/{container}", result="ALLOWED")
            return {"ok": True, "target": host_c, "zone": zone, "container": container, "tree": self._list_dir_tree(c_dir)}

        if op == "mkdir":
            if actor_c != host_c and area != "lounge":
                return {"ok": False, "error": "ACCESS_DENIED", "message": "访客不可在他人的 locker 中新建容器文件夹。"}
            ok, quota_or_err = self._guard_write(64)
            if not ok:
                return quota_or_err
            c_dir.mkdir(parents=True, exist_ok=True)
            self.reg.maybe_seal_dir(c_dir, owner=host_c, tier="L1" if zone == "lounge" else "L2")
            return {"ok": True, "created_container": str(c_dir), "quota": quota_or_err}

        try:
            fname = _normalize_item_filename(item_name)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_ITEM_NAME", "message": str(exc)}

        item_path = c_dir / fname

        if op == "put":
            payload = dict(item_data or {})
            payload.setdefault("name", fname[:-len(ITEM_EXT)])
            payload.setdefault("category", "item")
            payload.setdefault("description", "")
            payload.setdefault("owner", host_c)
            payload.setdefault("from", actor_c)
            payload.setdefault("quantity", 1)
            payload.setdefault("tags", [])
            payload["updated_at"] = now_iso()
            payload.setdefault("created_at", payload["updated_at"])
            serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            ok, quota_or_err = self._guard_write(len(serialized.encode("utf-8")))
            if not ok:
                return quota_or_err
            c_dir.mkdir(parents=True, exist_ok=True)
            self.reg.maybe_seal_dir(c_dir, owner=host_c, tier="L1" if zone == "lounge" else "L2")
            item_path.write_text(serialized, encoding="utf-8")
            self.reg.maybe_seal_objct(item_path, owner=host_c, origin="MCP", event="PUT", holder=host_c)
            if actor_c != host_c:
                self._log_visit(host_path, actor_c, action="item_put", area=f"{area}/{container}", result="ALLOWED", detail=f"放入 {fname}")
            return {"ok": True, "item_path": str(item_path), "item": json.loads(item_path.read_text(encoding="utf-8")), "quota": quota_or_err}

        if op == "inspect":
            if not item_path.is_file():
                return {"ok": False, "error": "ITEM_NOT_FOUND", "message": f"未找到物品: {item_path}"}
            if actor_c != host_c:
                self._log_visit(host_path, actor_c, action="item_inspect", area=f"{area}/{container}", result="ALLOWED", detail=f"查看 {fname}")
            return {"ok": True, "item_path": str(item_path), "item": json.loads(item_path.read_text(encoding="utf-8"))}

        if op == "move":
            if actor_c != host_c:
                return {"ok": False, "error": "ACCESS_DENIED", "message": "仅主人可以整理移动自己家中的物品容器。"}
            if not item_path.is_file():
                return {"ok": False, "error": "ITEM_NOT_FOUND", "message": f"未找到物品: {item_path}"}
            try:
                d_dir, _ = self._resolve_container_root(host_path, dest_zone or zone, dest_container or "")
            except ValueError as exc:
                return {"ok": False, "error": "INVALID_PATH", "message": str(exc)}
            d_dir.mkdir(parents=True, exist_ok=True)
            self.reg.maybe_seal_dir(d_dir, owner=host_c, tier="L1" if (dest_zone or zone) == "lounge" else "L2")
            dest_path = d_dir / fname
            item_path.replace(dest_path)
            self.reg.maybe_move_objct(item_path, dest_path, new_owner=host_c, event="MOVE")
            return {"ok": True, "from": str(item_path), "to": str(dest_path)}

        if op == "take":
            if not item_path.is_file():
                return {"ok": False, "error": "ITEM_NOT_FOUND", "message": f"未找到物品: {item_path}"}
            obj = json.loads(item_path.read_text(encoding="utf-8"))
            item_path.unlink()
            self.reg.maybe_remove_objct(item_path, asset_id=obj.get("asset_id"), event="TAKE")
            if actor_c != host_c:
                self._log_visit(host_path, actor_c, action="item_take", area=f"{area}/{container}", result="ALLOWED", detail=f"取走 {fname}")
            return {"ok": True, "taken_item": obj, "removed_path": str(item_path)}

        return {"ok": False, "error": "UNKNOWN_OP", "message": f"不支持的物品操作: {op}"}

    # ---------------- Visiting & Free Roam ----------------

    def visit(
        self,
        visitor: str,
        host: str,
        message: str = "",
        channel: str = "guestbook",
        gift_name: str = "",
        gift_data: Optional[Dict[str, Any]] = None,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """人形串门：留痕 + 留言板/信箱 + 可选赠礼 .objct + 双向关系更新。"""
        blocked = self._require_chat_mode(conversation_id, "visit")
        if blocked:
            return blocked

        visitor_c = resolve_character_name(visitor)
        host_info = self.ensure_home(host)
        visitor_info = self.ensure_home(visitor_c)
        host_c = host_info["canonical"]
        host_path = Path(host_info["home_path"])
        visitor_path = Path(visitor_info["home_path"])

        est_bytes = len(message.encode("utf-8")) + len(json.dumps(gift_data or {}, ensure_ascii=False).encode("utf-8")) + 512
        ok, quota_or_err = self._guard_write(est_bytes)
        if not ok:
            return quota_or_err

        sleep_queued = False
        if "sleep_queued_messages" in host_info.get("special_traits", []):
            combined_text = f"{visitor_c} {message} {gift_name} {json.dumps(gift_data or {}, ensure_ascii=False)}"
            if not any(kw in combined_text for kw in WAKE_KEYWORDS):
                sleep_queued = True

        result_entry: Dict[str, Any] = {
            "timestamp": now_iso(),
            "from": visitor_c,
            "message": message,
            "sleep_queued": sleep_queued,
        }

        if message:
            if channel == "mailbox":
                result_entry["read"] = False
                self._append_jsonl(host_path / "lounge/mailbox.jsonl", result_entry)
            else:
                self._append_jsonl(host_path / "lounge/guestbook.jsonl", result_entry)

        gift_res = None
        if gift_name:
            payload = dict(gift_data or {})
            payload.setdefault("from", visitor_c)
            payload.setdefault("category", "gift")
            gift_res = self.item_op(
                actor=visitor_c,
                target=host_c,
                op="put",
                zone="lounge",
                container="礼物篮",
                item_name=gift_name,
                item_data=payload,
                conversation_id=conversation_id,
            )

        detail_parts = []
        if message:
            detail_parts.append(f"在{('信箱' if channel == 'mailbox' else '留言板')}留话")
        if gift_name:
            detail_parts.append(f"在礼物篮放入 {gift_name}")
        if sleep_queued:
            detail_parts.append("(主人补觉中，已标记 sleep_queued)")

        log_rec = self._log_visit(
            host_path,
            visitor_c,
            action="visit",
            area="lounge",
            result="ALLOWED",
            detail="；".join(detail_parts) or "串门打招呼",
        )

        trust_gain = 2 if gift_name else 1
        self._update_relation(host_path, visitor_c, trust_delta=trust_gain, note_append=f"{visitor_c} 来访")
        self._update_relation(visitor_path, host_c, trust_delta=trust_gain, note_append=f"去 {host_c} 家串门")

        return {
            "ok": True,
            "visitor": visitor_c,
            "host": host_c,
            "channel": channel,
            "sleep_queued": sleep_queued,
            "visitor_log": log_rec,
            "gift": gift_res,
            "quota": quota_or_err,
        }

    def public_board(
        self,
        actor: str,
        action: str = "read",
        board: str = "bulletin",
        message: str = "",
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        blocked = self._require_chat_mode(conversation_id, f"public_board:{action}")
        if blocked:
            return blocked

        self.init_public_area()
        actor_c = resolve_character_name(actor)

        if action == "read":
            return {
                "ok": True,
                "global_rules": self.global_rules_path.read_text(encoding="utf-8"),
                "bulletin": self.bulletin_path.read_text(encoding="utf-8"),
                "cafe_recent": self._read_jsonl(self.cafe_path, limit=20),
                "quota_alert": json.loads(self.quota_alert_path.read_text(encoding="utf-8")),
            }

        if action == "post":
            if not message.strip():
                return {"ok": False, "error": "EMPTY_MESSAGE", "message": "留言内容不能为空"}
            ok, quota_or_err = self._guard_write(len(message.encode("utf-8")) + 128)
            if not ok:
                return quota_or_err
            if board == "cafe":
                rec = {"timestamp": now_iso(), "speaker": actor_c, "message": message.strip()}
                self._append_jsonl(self.cafe_path, rec)
                return {"ok": True, "board": "cafe", "record": rec, "quota": quota_or_err}
            line = f"- [{now_iso()}] **{actor_c}**：{message.strip()}\n"
            with self.bulletin_path.open("a", encoding="utf-8") as f:
                f.write(line)
            self.reg.maybe_seal_doc(self.bulletin_path, immutable=False)
            return {"ok": True, "board": "bulletin", "posted": line.strip(), "quota": quota_or_err}

        return {"ok": False, "error": "UNKNOWN_ACTION", "message": f"不支持的公共区操作: {action}"}

    def free_roam(
        self,
        count: int = 3,
        seed: Optional[int] = None,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """手动触发一轮格里芬人形自由活动/串门并真实落盘。"""
        blocked = self._require_chat_mode(conversation_id, "free_roam")
        if blocked:
            return blocked

        self.init_base()
        rng = random.Random(seed)
        scenarios = [
            ("UMP9", "UMP45", "45姐！我顺路买了热的黑咖啡放你门口啦，记得休息一下哦 :3", "mailbox", "热黑咖啡.objct", {"description": "便利店现磨热黑咖啡，杯套上画着小笑脸。", "tags": ["饮料", "404小队"]}),
            ("M4 SOPMOD II", "M4A1", "M4！我刚整理出一个超亮的铁血指示灯，放在你客厅礼物篮里了，晚上一起吃饭吧！", "guestbook", "铁血指示灯.objct", {"description": "拆下来的红色指示灯模块，被改造成了小夜灯。", "tags": ["零件", "礼物"]}),
            ("HK416", "G11", "G11！别睡了，我把新的能量饮料放门口了，十分钟后集合整备！", "mailbox", "冰镇能量饮料_补给.objct", {"description": "416 顺手带来的冰镇饮料，附带严厉的便利贴。", "tags": ["饮料", "HK416"]}),
            ("RO635", "AR15", "AR15，本周基地安防与访客日志审计完毕，副本已归档，有任何异常请随时呼叫我。", "mailbox", "", None),
            ("M16A1", "M4A1", "刚路过客厅，留了份新的战术路线批注。别总一个人扛着，有事叫大家。", "guestbook", "旧战术地图批注.objct", {"description": "用红蓝铅笔标满撤离点与补给线的折叠地图。", "tags": ["战术", "AR小队"]}),
            ("UMP45", "RO635", "顺路打个招呼，基地的监控网挺规整的嘛，辛苦啦。", "guestbook", "", None),
        ]
        chosen = rng.sample(scenarios, k=min(max(1, count), len(scenarios)))
        events = []
        for visitor, host, msg, ch, gname, gdata in chosen:
            ev = self.visit(
                visitor=visitor,
                host=host,
                message=msg,
                channel=ch,
                gift_name=gname,
                gift_data=gdata,
                conversation_id=conversation_id,
            )
            events.append(ev)

        cafe_speaker = rng.choice(["UMP9", "M16A1", "M4 SOPMOD II", "RO635"])
        cafe_line = {
            "UMP9": "今天的咖啡厅好热闹呀，大家串门都挺积极的！",
            "M16A1": "后勤今天新到了批咖啡豆，味道比平时顺口。",
            "M4 SOPMOD II": "刚给好多人的礼物篮塞了小玩意，大家看到一定会开心吧！",
            "RO635": "已核对基地公共区公告栏与存储容量状态，一切秩序良好。",
        }[cafe_speaker]
        cafe_res = self.public_board(cafe_speaker, action="post", board="cafe", message=cafe_line, conversation_id=conversation_id)

        return {
            "ok": True,
            "event_count": len(events),
            "events": events,
            "cafe_event": cafe_res,
            "quota": self.storage_status(),
        }


# ---------------- CLI Entrypoint ----------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="格里芬家园管理 CLI")
    p.add_argument("--root", type=Path, default=None, help="覆盖格里芬目录路径")
    p.add_argument("--state", type=Path, default=None, help="覆盖 state.json 路径")
    p.add_argument("--session", type=str, default=None, help="当前会话 conversation_id")

    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="初始化格里芬公共区与首批 9 位核心角色家目录")
    sub.add_parser("status", help="查看 5 GB 容量占用与预警状态")
    sub.add_parser("compress", help="手动压缩归档旧日志")

    p_sum = sub.add_parser("summary", help="单向写入会话纪要（非 Chat 模式可用）")
    p_sum.add_argument("--char", required=True)
    p_sum.add_argument("--cid", required=True)
    p_sum.add_argument("--title", default="会话纪要")
    p_sum.add_argument("--text", required=True)

    p_read = sub.add_parser("read", help="读取家目录（仅 Chat 模式）")
    p_read.add_argument("--actor", required=True)
    p_read.add_argument("--target", required=True)
    p_read.add_argument("--area", default="overview")
    p_read.add_argument("--stealth", action="store_true")

    p_visit = sub.add_parser("visit", help="串门留言/送 .objct 礼物（仅 Chat 模式）")
    p_visit.add_argument("--visitor", required=True)
    p_visit.add_argument("--host", required=True)
    p_visit.add_argument("--msg", default="")
    p_visit.add_argument("--channel", default="guestbook", choices=["guestbook", "mailbox"])
    p_visit.add_argument("--gift", default="")

    p_fr = sub.add_parser("free-roam", help="触发一轮自由活动/串门（仅 Chat 模式）")
    p_fr.add_argument("--count", type=int, default=3)
    p_fr.add_argument("--seed", type=int, default=None)
    return p


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    mgr = GriffinHomeManager(griffin_root=args.root, state_path=args.state)
    if args.cmd == "init":
        res = mgr.init_base()
    elif args.cmd == "status":
        res = mgr.storage_status()
    elif args.cmd == "compress":
        res = mgr.compress_old_logs()
    elif args.cmd == "summary":
        res = mgr.write_session_summary(args.char, args.cid, args.text, title=args.title)
    elif args.cmd == "read":
        res = mgr.read_home(args.actor, args.target, area=args.area, conversation_id=args.session, stealth_probe=args.stealth)
    elif args.cmd == "visit":
        res = mgr.visit(args.visitor, args.host, message=args.msg, channel=args.channel, gift_name=args.gift, conversation_id=args.session)
    elif args.cmd == "free-roam":
        res = mgr.free_roam(count=args.count, seed=args.seed, conversation_id=args.session)
    else:
        return 2

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
