#!/usr/bin/env python3
"""格里芬 `.mny` 类加密货币流通系统引擎（Griffin Economy Manager）。

核心特性：
1. 物理可感知的 UTXO 钞票（`.mny`）：
   - 货币名称：`采购币`（整数最小单位 `1 采购币`）；
   - 每张未花费余额对应持有人 `wallet/<tx8>_<idx>_<amount>采购币.mny` 文件；
   - 支持自动找零、零钱合并（consolidate）、后勤商店消费回流国库。
2. 纯标准库 RFC 8032 Ed25519 非对称签名：
   - 每个账户（`格里芬后勤` / `指挥官` / 各位人形）拥有独立 Ed25519 公私钥对；
   - 私钥物理隔离存放在 `~/.gemini/config/plugins/gfl-voice/.griffin_keys/keys.json`（权限 `0o600`）；
   - 公钥公开登记在 `<griffin_root>/_meta/economy/public_keys.json`，任何人可仅凭公钥验钞与审计整链。
3. 哈希链不可篡改账本 + 三重防伪：
   - 追加式哈希链 `_meta/economy/chain.jsonl`（`prev_hash -> tx_id -> block_hash + seal_sig`）；
   - 状态索引 `_meta/economy/utxo_state.json`（含 `active_utxos` 与 `spent_nullifiers`）；
   - 精准识别 `VALID` / `COUNTERFEIT` / `TAMPERED_SIGNATURE` / `DOUBLE_SPEND` / `OWNER_MISMATCH` / `CHAIN_INTEGRITY_BROKEN`。
4. 并发安全与模式隔离：
   - `fcntl.flock(LOCK_EX)` 保护 `_meta/economy/.ledger.lock`，严格遵守全局锁序 `.gchat.lock -> .ledger.lock`；
   - 所有写入走 `GriffinHomeManager._guard_write()` 受 5 GiB 配额保护；
   - 非 Chat 模式仅允许 `issue_work_reward` 单向发薪，严禁读取或泄露家目录隐私。
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import ed25519_pure as ed25519  # noqa: E402
from griffin_home import (  # noqa: E402
    CORE_DOLLS,
    ITEM_EXT,
    GriffinHomeManager,
    now_iso,
    resolve_character_name,
)

MNY_EXT = ".mny"
MNY_VERSION = "1.0"
CURRENCY_NAME = "采购币"
TREASURY_ACCOUNT = "格里芬后勤"
COMMANDER_ACCOUNT = "指挥官"

GENESIS_TREASURY_AMOUNT = 1_000_000
GENESIS_COMMANDER_AMOUNT = 10_000
GENESIS_DOLL_AMOUNT = 500
DEFAULT_WORK_REWARD_AMOUNT = 50

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")
)
DEFAULT_KEYS_DIR = Path(
    os.environ.get(
        "GFL_KEYS_DIR",
        str(DEFAULT_CONFIG_DIR / "plugins" / "gfl-voice" / ".griffin_keys"),
    )
)

ACCOUNT_ALIASES: Dict[str, str] = {
    "指挥官": COMMANDER_ACCOUNT,
    "commander": COMMANDER_ACCOUNT,
    "user": COMMANDER_ACCOUNT,
    "skk": COMMANDER_ACCOUNT,
    "格里芬后勤": TREASURY_ACCOUNT,
    "treasury": TREASURY_ACCOUNT,
    "国库": TREASURY_ACCOUNT,
    "后勤": TREASURY_ACCOUNT,
    "logistics": TREASURY_ACCOUNT,
    "mint": TREASURY_ACCOUNT,
}

NOTE_SIGN_FIELDS = (
    "version",
    "currency",
    "utxo_id",
    "tx_id",
    "output_index",
    "block_height",
    "owner",
    "amount",
    "issued_at",
    "memo",
)


def resolve_account_name(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        raise ValueError("账户名不能为空")
    key = raw.lower()
    if key in ACCOUNT_ALIASES:
        return ACCOUNT_ALIASES[key]
    return resolve_character_name(raw)


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_text(path: Path, text: str, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _note_signing_payload(note: Dict[str, Any]) -> Dict[str, Any]:
    return {k: note[k] for k in NOTE_SIGN_FIELDS}


def _block_hash_payload(block: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "height": block["height"],
        "prev_hash": block["prev_hash"],
        "timestamp": block["timestamp"],
        "tx_id": block["tx"]["tx_id"],
        "sender_sig": block["tx"]["sender_sig"],
    }


def _mny_filename(tx_id: str, output_index: int, amount: int) -> str:
    return f"{tx_id[:8]}_{output_index}_{amount}{CURRENCY_NAME}{MNY_EXT}"


def ensure_default_shop_catalog(shop_path: Path) -> Path:
    """Create default 格里芬公共区/后勤商店.json if missing."""
    if shop_path.is_file():
        return shop_path
    default_shop = {
        "version": "1.0",
        "currency": CURRENCY_NAME,
        "updated_at": now_iso(),
        "items": [
            {
                "item_id": "black_coffee",
                "name": "现磨黑咖啡",
                "category": "drink",
                "price": 15,
                "description": "格里芬咖啡厅现磨微苦黑咖啡，加班与值夜班的常备提神饮品。",
                "tags": ["饮料", "咖啡"],
                "note": "趁热喝口感最佳。",
            },
            {
                "item_id": "mint_candy",
                "name": "铁盒薄荷糖",
                "category": "snack",
                "price": 20,
                "description": "清凉提神的铁盒装薄荷糖，适合随身携带或分给队友。",
                "tags": ["零食", "分享"],
                "note": "UMP9 强烈推荐款。",
            },
            {
                "item_id": "energy_drink",
                "name": "冰镇能量饮料",
                "category": "drink",
                "price": 25,
                "description": "高咖啡因罐装能量饮料，能瞬间把打瞌睡的人形拉回清醒。",
                "tags": ["饮料", "唤醒"],
                "note": "对 G11 有奇效。",
            },
            {
                "item_id": "strawberry_cake",
                "name": "咖啡厅草莓蛋糕",
                "category": "snack",
                "price": 45,
                "description": "每日限量供应的奶油草莓切片蛋糕，甜度恰到好处。",
                "tags": ["点心", "甜品"],
                "note": "下午茶与聚会人气款。",
            },
            {
                "item_id": "ap_ammo_pack",
                "name": "5.56mm特制穿甲弹组",
                "category": "gear",
                "price": 120,
                "description": "后勤精装穿甲弹药补给包，适配 AR 小队与 404 突击步枪。",
                "tags": ["装备", "弹药"],
                "note": "实弹演习与高危委托专用。",
            },
            {
                "item_id": "gun_maintenance_kit",
                "name": "精密枪械保养套装",
                "category": "gear",
                "price": 150,
                "description": "含专用枪油、碳纤维通条与防静电擦拭布的整备工具盒。",
                "tags": ["装备", "保养"],
                "note": "AR15 与 HK416 长期回购品。",
            },
            {
                "item_id": "holo_sight_kit",
                "name": "光学瞄具校准模块",
                "category": "gear",
                "price": 280,
                "description": "便携激光归零仪与镀膜备用镜片组，提升中远距离首发命中率。",
                "tags": ["装备", "精密"],
                "note": "请避免剧烈碰撞。",
            },
            {
                "item_id": "ew_mod_chip",
                "name": "战术电子战改装芯片",
                "category": "gear",
                "price": 300,
                "description": "军规级低功耗加密协处理器，可用于电子干扰终端与通信加固。",
                "tags": ["电子战", "改装"],
                "note": "UMP45 偶尔会批量采购的稀有件。",
            },
            {
                "item_id": "festival_gift_box",
                "name": "格里芬节日礼盒",
                "category": "gift",
                "price": 200,
                "description": "系着丝带的精装礼盒，内含手工饼干、香薰茶包与手写贺卡。",
                "tags": ["礼物", "节日"],
                "note": "串门送礼的体面之选。",
            },
            {
                "item_id": "oath_ring_voucher",
                "name": "誓约礼盒纪念章",
                "category": "keepsake",
                "price": 500,
                "description": "刻有格里芬徽记的纯银纪念章与绒布礼盒，象征长久信赖。",
                "tags": ["纪念", "珍藏"],
                "note": "仅在后勤精品柜台限量供应。",
            },
        ],
    }
    _atomic_write_text(shop_path, json.dumps(default_shop, ensure_ascii=False, indent=2) + "\n")
    return shop_path


class GriffinEconomyManager:
    def __init__(
        self,
        home_mgr: Optional[GriffinHomeManager] = None,
        keys_dir: Optional[Path] = None,
        griffin_root: Optional[Path] = None,
        state_path: Optional[Path] = None,
    ) -> None:
        if home_mgr is not None:
            self.home_mgr = home_mgr
        else:
            self.home_mgr = GriffinHomeManager(griffin_root=griffin_root, state_path=state_path)

        env_keys = os.environ.get("GRIFFIN_KEYS_DIR")
        self.keys_dir = Path(keys_dir or env_keys or DEFAULT_KEYS_DIR)
        self.keys_path = self.keys_dir / "keys.json"

        self.economy_dir = self.home_mgr.meta_dir / "economy"
        self.public_keys_path = self.economy_dir / "public_keys.json"
        self.chain_path = self.economy_dir / "chain.jsonl"
        self.state_file_path = self.economy_dir / "utxo_state.json"
        self.lock_path = self.economy_dir / ".ledger.lock"
        self.commander_office_dir = self.home_mgr.root / "指挥官办公室"
        self.commander_wallet_dir = self.commander_office_dir / "wallet"
        self.treasury_wallet_dir = self.economy_dir / "treasury_wallet"
        self.shop_path = self.home_mgr.public_dir / "后勤商店.json"

    # ---------------- Locking & Key Management ----------------

    @contextmanager
    def _ledger_locked(self):
        self.economy_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lock_f:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)

    def _load_private_keys(self) -> Dict[str, Dict[str, str]]:
        if self.keys_path.is_file():
            data = json.loads(self.keys_path.read_text(encoding="utf-8"))
            return data.get("accounts", {})
        return {}

    def _save_private_keys(self, accounts: Dict[str, Dict[str, str]]) -> None:
        self.keys_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.keys_dir, 0o700)
        except OSError:
            pass
        payload = {
            "version": "1.0",
            "algorithm": "Ed25519-RFC8032",
            "updated_at": now_iso(),
            "accounts": accounts,
        }
        _atomic_write_text(
            self.keys_path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            mode=0o600,
        )

    def _load_public_keys(self) -> Dict[str, str]:
        if self.public_keys_path.is_file():
            data = json.loads(self.public_keys_path.read_text(encoding="utf-8"))
            return dict(data.get("accounts", {}))
        return {}

    def _save_public_keys(self, pub_accounts: Dict[str, str]) -> None:
        payload = {
            "version": "1.0",
            "algorithm": "Ed25519-RFC8032",
            "currency": CURRENCY_NAME,
            "mint_account": TREASURY_ACCOUNT,
            "updated_at": now_iso(),
            "accounts": pub_accounts,
        }
        _atomic_write_text(
            self.public_keys_path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )

    def _ensure_keypair_unlocked(self, account: str) -> Tuple[str, str]:
        """Ensure Ed25519 keypair exists for account; return (seed_hex, pub_hex)."""
        priv_accounts = self._load_private_keys()
        pub_accounts = self._load_public_keys()

        changed_priv = False
        changed_pub = False

        if account not in priv_accounts:
            seed_hex, pub_hex = ed25519.generate_keypair_hex()
            priv_accounts[account] = {
                "seed_hex": seed_hex,
                "public_key_hex": pub_hex,
                "created_at": now_iso(),
            }
            changed_priv = True
        else:
            seed_hex = priv_accounts[account]["seed_hex"]
            pub_hex = priv_accounts[account]["public_key_hex"]

        if pub_accounts.get(account) != pub_hex:
            pub_accounts[account] = pub_hex
            changed_pub = True

        if changed_priv:
            self._save_private_keys(priv_accounts)
        if changed_pub or not self.public_keys_path.is_file():
            self._save_public_keys(pub_accounts)

        return seed_hex, pub_hex

    def _wallet_dir(self, account: str) -> Path:
        if account == COMMANDER_ACCOUNT:
            self.commander_wallet_dir.mkdir(parents=True, exist_ok=True)
            self.home_mgr.reg.maybe_seal_dir(self.commander_wallet_dir, owner=COMMANDER_ACCOUNT, tier="L3")
            return self.commander_wallet_dir
        if account == TREASURY_ACCOUNT:
            self.treasury_wallet_dir.mkdir(parents=True, exist_ok=True)
            return self.treasury_wallet_dir
        info = self.home_mgr.ensure_home(account)
        wdir = Path(info["home_path"]) / "wallet"
        wdir.mkdir(parents=True, exist_ok=True)
        self.home_mgr.reg.maybe_seal_dir(wdir, owner=info["canonical"], tier="L3")
        return wdir

    def _infer_wallet_owner_from_path(self, file_path: Path) -> Optional[str]:
        try:
            resolved = file_path.resolve()
        except OSError:
            resolved = file_path
        root_res = self.home_mgr.root.resolve()
        cmd_wallet_res = self.commander_wallet_dir.resolve()
        treasury_wallet_res = self.treasury_wallet_dir.resolve()

        if resolved.parent == cmd_wallet_res or cmd_wallet_res in resolved.parents:
            return COMMANDER_ACCOUNT
        if resolved.parent == treasury_wallet_res or treasury_wallet_res in resolved.parents:
            return TREASURY_ACCOUNT

        if root_res in resolved.parents:
            rel = resolved.relative_to(root_res)
            parts = rel.parts
            if len(parts) >= 3 and parts[1] == "wallet":
                home_dir_name = parts[0]
                reg = self.home_mgr._load_registry()
                for canonical, info in reg.get("homes", {}).items():
                    if info.get("home_dir") == home_dir_name:
                        return canonical
                for canonical, spec in CORE_DOLLS.items():
                    if spec.get("home_dir") == home_dir_name:
                        return canonical
                if home_dir_name.endswith("的家"):
                    return resolve_character_name(home_dir_name[:-2])
        return None

    # ---------------- State & Chain Helpers ----------------

    def _load_utxo_state(self) -> Dict[str, Any]:
        if self.state_file_path.is_file():
            return json.loads(self.state_file_path.read_text(encoding="utf-8"))
        return {
            "version": "1.0",
            "currency": CURRENCY_NAME,
            "height": -1,
            "last_block_hash": "0" * 64,
            "active_utxos": {},
            "spent_nullifiers": {},
            "onboarded_accounts": [],
            "updated_at": now_iso(),
        }

    def _save_utxo_state(self, state: Dict[str, Any]) -> None:
        state["updated_at"] = now_iso()
        _atomic_write_text(
            self.state_file_path,
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        )

    def _append_block_unlocked(self, block: Dict[str, Any]) -> None:
        self.economy_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.chain_path.open("a", encoding="utf-8") as f:
            f.write(line)
            f.flush()

    def _read_chain_blocks(self) -> List[Dict[str, Any]]:
        if not self.chain_path.is_file():
            return []
        blocks: List[Dict[str, Any]] = []
        for ln in self.chain_path.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if not s:
                continue
            blocks.append(json.loads(s))
        return blocks

    def _build_and_commit_tx_unlocked(
        self,
        state: Dict[str, Any],
        tx_type: str,
        sender: str,
        recipient: str,
        amount: int,
        input_utxo_ids: List[str],
        output_specs: List[Tuple[str, int]],
        memo: str,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
        """Build signed tx + block, commit to chain.jsonl & utxo_state.json, update physical .mny files."""
        ts = now_iso()
        height = int(state["height"]) + 1
        prev_hash = str(state["last_block_hash"])

        sender_seed, sender_pub = self._ensure_keypair_unlocked(sender)
        mint_seed, mint_pub = self._ensure_keypair_unlocked(TREASURY_ACCOUNT)
        for out_owner, _ in output_specs:
            self._ensure_keypair_unlocked(out_owner)

        tx_core = {
            "tx_type": tx_type,
            "currency": CURRENCY_NAME,
            "sender": sender,
            "recipient": recipient,
            "amount": int(amount),
            "inputs": list(input_utxo_ids),
            "outputs": [
                {"output_index": idx, "owner": out_owner, "amount": int(out_amt)}
                for idx, (out_owner, out_amt) in enumerate(output_specs)
            ],
            "memo": memo,
            "timestamp": ts,
            "nonce": secrets.token_hex(8),
        }
        tx_core_bytes = _canonical_bytes(tx_core)
        tx_id = _sha256_hex(tx_core_bytes)
        sender_sig = ed25519.sign_hex(sender_seed, tx_core_bytes)

        output_notes: List[Dict[str, Any]] = []
        for idx, (out_owner, out_amt) in enumerate(output_specs):
            utxo_id = f"u_{tx_id[:20]}_{idx}"
            note: Dict[str, Any] = {
                "version": MNY_VERSION,
                "currency": CURRENCY_NAME,
                "utxo_id": utxo_id,
                "tx_id": tx_id,
                "output_index": idx,
                "block_height": height,
                "owner": out_owner,
                "amount": int(out_amt),
                "issued_at": ts,
                "memo": memo,
                "mint_pubkey": mint_pub,
            }
            note["mint_sig"] = ed25519.sign_hex(mint_seed, _canonical_bytes(_note_signing_payload(note)))
            output_notes.append(note)

        block: Dict[str, Any] = {
            "height": height,
            "prev_hash": prev_hash,
            "timestamp": ts,
            "tx": {
                "tx_id": tx_id,
                "tx_core": tx_core,
                "sender_pubkey": sender_pub,
                "sender_sig": sender_sig,
                "outputs": output_notes,
            },
        }
        block_hash = _sha256_hex(_canonical_bytes(_block_hash_payload(block)))
        block["block_hash"] = block_hash
        block["seal_pubkey"] = mint_pub
        block["seal_sig"] = ed25519.sign_hex(mint_seed, block_hash.encode("ascii"))

        # Persist chain first, then state, then physical .mny files
        self._append_block_unlocked(block)

        burned_files: List[str] = []
        for uid in input_utxo_ids:
            old_utxo = state["active_utxos"].pop(uid)
            state["spent_nullifiers"][uid] = {
                "spent_in_tx": tx_id,
                "spent_at": ts,
                "spent_by": sender,
                "amount": old_utxo["amount"],
                "owner": old_utxo["owner"],
            }
            old_path_str = old_utxo.get("file_path")
            if old_path_str:
                old_p = Path(old_path_str)
                if old_p.is_file():
                    try:
                        old_p.unlink()
                        burned_files.append(str(old_p))
                    except OSError:
                        pass

        created_files: List[str] = []
        for note in output_notes:
            wdir = self._wallet_dir(note["owner"])
            fname = _mny_filename(tx_id, note["output_index"], note["amount"])
            fpath = wdir / fname
            _atomic_write_text(fpath, json.dumps(note, ensure_ascii=False, indent=2) + "\n")
            created_files.append(str(fpath))
            state["active_utxos"][note["utxo_id"]] = {
                "utxo_id": note["utxo_id"],
                "tx_id": note["tx_id"],
                "output_index": note["output_index"],
                "block_height": note["block_height"],
                "owner": note["owner"],
                "amount": note["amount"],
                "issued_at": note["issued_at"],
                "memo": note["memo"],
                "mint_sig": note["mint_sig"],
                "file_path": str(fpath),
            }

        state["height"] = height
        state["last_block_hash"] = block_hash
        self._save_utxo_state(state)

        return block, output_notes, created_files

    def _account_utxos_unlocked(self, state: Dict[str, Any], account: str) -> List[Dict[str, Any]]:
        utxos = [u for u in state["active_utxos"].values() if u["owner"] == account]
        utxos.sort(key=lambda u: (int(u["amount"]), int(u["block_height"]), u["utxo_id"]))
        return utxos

    def _account_balance_unlocked(self, state: Dict[str, Any], account: str) -> int:
        return sum(int(u["amount"]) for u in state["active_utxos"].values() if u["owner"] == account)

    def _select_utxos_unlocked(self, state: Dict[str, Any], sender: str, amount: int) -> Tuple[List[Dict[str, Any]], int]:
        utxos = self._account_utxos_unlocked(state, sender)
        # Prefer exact match if available
        for u in utxos:
            if int(u["amount"]) == amount:
                return [u], amount
        selected: List[Dict[str, Any]] = []
        total = 0
        for u in utxos:
            selected.append(u)
            total += int(u["amount"])
            if total >= amount:
                break
        return selected, total

    def _maybe_onboard_doll_unlocked(self, account: str, state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Auto-grant initial 500 采购币 from treasury when a newly created doll first uses the economy."""
        if account in (TREASURY_ACCOUNT, COMMANDER_ACCOUNT):
            return None
        onboarded = set(state.get("onboarded_accounts", []))
        if account in onboarded:
            return None
        self._wallet_dir(account)
        self._ensure_keypair_unlocked(account)
        if self._account_balance_unlocked(state, account) > 0:
            onboarded.add(account)
            state["onboarded_accounts"] = sorted(onboarded)
            self._save_utxo_state(state)
            return None

        selected, total = self._select_utxos_unlocked(state, TREASURY_ACCOUNT, GENESIS_DOLL_AMOUNT)
        if total < GENESIS_DOLL_AMOUNT:
            onboarded.add(account)
            state["onboarded_accounts"] = sorted(onboarded)
            self._save_utxo_state(state)
            return None

        outputs: List[Tuple[str, int]] = [(account, GENESIS_DOLL_AMOUNT)]
        change = total - GENESIS_DOLL_AMOUNT
        if change > 0:
            outputs.append((TREASURY_ACCOUNT, change))

        block, _, created = self._build_and_commit_tx_unlocked(
            state=state,
            tx_type="doll_onboarding",
            sender=TREASURY_ACCOUNT,
            recipient=account,
            amount=GENESIS_DOLL_AMOUNT,
            input_utxo_ids=[u["utxo_id"] for u in selected],
            output_specs=outputs,
            memo=f"新报到人形初始安家津贴（{account}）",
        )
        onboarded.add(account)
        state["onboarded_accounts"] = sorted(onboarded)
        self._save_utxo_state(state)
        return {"tx_id": block["tx"]["tx_id"], "amount": GENESIS_DOLL_AMOUNT, "created_files": created}

    # ---------------- Genesis ----------------

    def ensure_genesis(self) -> Dict[str, Any]:
        """Idempotently initialize genesis block, Ed25519 keys, commander wallet & core doll wallets."""
        self.home_mgr.init_public_area()
        with self._ledger_locked():
            self.commander_wallet_dir.mkdir(parents=True, exist_ok=True)
            self.treasury_wallet_dir.mkdir(parents=True, exist_ok=True)

            if self.chain_path.is_file() and self.chain_path.stat().st_size > 0:
                state = self._load_utxo_state()
                return {
                    "ok": True,
                    "already_initialized": True,
                    "currency": CURRENCY_NAME,
                    "height": state.get("height", 0),
                    "active_utxo_count": len(state.get("active_utxos", {})),
                    "commander_wallet": str(self.commander_wallet_dir),
                    "public_keys_path": str(self.public_keys_path),
                }

            # Ensure all core dolls and registered homes exist with wallet/
            reg = self.home_mgr._load_registry()
            doll_accounts: List[str] = []
            for canonical in CORE_DOLLS:
                self.home_mgr.ensure_home(canonical)
                doll_accounts.append(canonical)
            for canonical in sorted(reg.get("homes", {}).keys()):
                if canonical not in doll_accounts:
                    self.home_mgr.ensure_home(canonical)
                    doll_accounts.append(canonical)

            output_specs: List[Tuple[str, int]] = [
                (TREASURY_ACCOUNT, GENESIS_TREASURY_AMOUNT),
                (COMMANDER_ACCOUNT, GENESIS_COMMANDER_AMOUNT),
            ]
            for d in doll_accounts:
                output_specs.append((d, GENESIS_DOLL_AMOUNT))

            total_supply = sum(amt for _, amt in output_specs)
            est_bytes = len(output_specs) * 1024 + 4096
            ok, quota_or_err = self.home_mgr._guard_write(est_bytes)
            if not ok:
                return quota_or_err

            state = self._load_utxo_state()
            state["onboarded_accounts"] = sorted(doll_accounts)
            block, notes, created_files = self._build_and_commit_tx_unlocked(
                state=state,
                tx_type="genesis",
                sender=TREASURY_ACCOUNT,
                recipient="ALL_GENESIS_ACCOUNTS",
                amount=total_supply,
                input_utxo_ids=[],
                output_specs=output_specs,
                memo="格里芬采购币创世区块发行",
            )
            return {
                "ok": True,
                "already_initialized": False,
                "currency": CURRENCY_NAME,
                "height": block["height"],
                "tx_id": block["tx"]["tx_id"],
                "block_hash": block["block_hash"],
                "total_supply": total_supply,
                "funded_accounts": [o for o, _ in output_specs],
                "created_files_count": len(created_files),
                "commander_wallet": str(self.commander_wallet_dir),
                "public_keys_path": str(self.public_keys_path),
                "quota": quota_or_err,
            }

    # ---------------- Verification & Audit ----------------

    def _verify_mny_unlocked(
        self,
        file_path: Path,
        state: Dict[str, Any],
        pub_keys: Dict[str, str],
        expected_owner: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not file_path.is_file():
            return {
                "ok": False,
                "valid": False,
                "status": "FILE_NOT_FOUND",
                "file_path": str(file_path),
                "message": f"未找到票据文件: {file_path}",
            }

        raw_bytes = file_path.read_bytes()
        if len(raw_bytes) == 0:
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "message": "检测到 0 字节空文件，无合法票据结构与 Ed25519 铸币签名，判定为假钞（COUNTERFEIT）。",
            }

        try:
            note = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "message": "文件不是合法 UTF-8 JSON 格式，判定为假钞（COUNTERFEIT）。",
            }

        if not isinstance(note, dict):
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "message": "票据内容不是 JSON 对象，判定为假钞（COUNTERFEIT）。",
            }

        missing = [k for k in (*NOTE_SIGN_FIELDS, "mint_sig") if k not in note]
        if missing:
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "missing_fields": missing,
                "message": f"票据缺少关键字段 {missing}，判定为假钞（COUNTERFEIT）。",
            }

        if note.get("currency") != CURRENCY_NAME or not isinstance(note.get("amount"), int) or note["amount"] <= 0:
            # Could be tampered currency/amount on a real utxo_id
            utxo_id = str(note.get("utxo_id", ""))
            if utxo_id in state.get("active_utxos", {}) or utxo_id in state.get("spent_nullifiers", {}):
                return {
                    "ok": False,
                    "valid": False,
                    "status": "TAMPERED_SIGNATURE",
                    "file_path": str(file_path),
                    "utxo_id": utxo_id,
                    "message": "票据币种或金额字段异常，与链上记录不符，判定为篡改票据（TAMPERED_SIGNATURE）。",
                }
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "message": "票据币种或金额非法，判定为假钞（COUNTERFEIT）。",
            }

        mint_pub = pub_keys.get(TREASURY_ACCOUNT, "")
        utxo_id = str(note["utxo_id"])
        sig_hex = str(note.get("mint_sig", ""))
        payload_bytes = _canonical_bytes(_note_signing_payload(note))
        sig_ok = bool(mint_pub) and ed25519.verify_hex(mint_pub, payload_bytes, sig_hex)

        if not sig_ok:
            in_ledger = utxo_id in state.get("active_utxos", {}) or utxo_id in state.get("spent_nullifiers", {})
            if in_ledger:
                return {
                    "ok": False,
                    "valid": False,
                    "status": "TAMPERED_SIGNATURE",
                    "file_path": str(file_path),
                    "utxo_id": utxo_id,
                    "message": "Ed25519 铸币局签名校验失败：票据字段（如金额/持有人/备注）已被篡改！",
                }
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "utxo_id": utxo_id,
                "message": "Ed25519 铸币局签名无效且账本无此 UTXO，判定为假钞（COUNTERFEIT）。",
            }

        # Valid mint signature -> check double spend
        if utxo_id in state.get("spent_nullifiers", {}):
            spent_info = state["spent_nullifiers"][utxo_id]
            return {
                "ok": False,
                "valid": False,
                "status": "DOUBLE_SPEND",
                "file_path": str(file_path),
                "utxo_id": utxo_id,
                "spent_info": spent_info,
                "message": f"双花拦截：UTXO {utxo_id} 已于交易 {spent_info.get('spent_in_tx', '')[:12]} 中花费并作废！",
            }

        active = state.get("active_utxos", {}).get(utxo_id)
        if active is None:
            return {
                "ok": False,
                "valid": False,
                "status": "COUNTERFEIT",
                "file_path": str(file_path),
                "utxo_id": utxo_id,
                "message": f"账本活跃集中不存在 UTXO {utxo_id}，判定为非法票据（COUNTERFEIT）。",
            }

        if (
            active["owner"] != note["owner"]
            or int(active["amount"]) != int(note["amount"])
            or active["tx_id"] != note["tx_id"]
        ):
            return {
                "ok": False,
                "valid": False,
                "status": "TAMPERED_SIGNATURE",
                "file_path": str(file_path),
                "utxo_id": utxo_id,
                "message": "票据内容与链上活跃 UTXO 不一致，判定为篡改票据（TAMPERED_SIGNATURE）。",
            }

        check_owner: Optional[str] = None
        if expected_owner:
            check_owner = resolve_account_name(expected_owner)
        else:
            check_owner = self._infer_wallet_owner_from_path(file_path)

        if check_owner and note["owner"] != check_owner:
            return {
                "ok": False,
                "valid": False,
                "status": "OWNER_MISMATCH",
                "file_path": str(file_path),
                "utxo_id": utxo_id,
                "note_owner": note["owner"],
                "expected_owner": check_owner,
                "message": f"归属不符：该票据链上持有人为 {note['owner']}，但出现在 {check_owner} 的校验上下文中。",
            }

        return {
            "ok": True,
            "valid": True,
            "status": "VALID",
            "file_path": str(file_path),
            "utxo_id": utxo_id,
            "tx_id": note["tx_id"],
            "owner": note["owner"],
            "amount": note["amount"],
            "currency": CURRENCY_NAME,
            "block_height": note["block_height"],
            "issued_at": note["issued_at"],
            "memo": note["memo"],
            "message": f"验钞通过：真钞 {note['amount']} {CURRENCY_NAME}（持有人：{note['owner']}，Ed25519 签名与链上状态均有效）。",
        }

    def verify_mny(
        self,
        file_path: str | Path,
        expected_owner: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if conversation_id is not None:
            blocked = self.home_mgr._require_chat_mode(conversation_id, "verify_mny")
            if blocked:
                return blocked
        self.ensure_genesis()
        with self._ledger_locked():
            state = self._load_utxo_state()
            pub_keys = self._load_public_keys()
            return self._verify_mny_unlocked(Path(file_path), state, pub_keys, expected_owner=expected_owner)

    def _verify_chain_unlocked(self) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """Verify entire chain.jsonl using only public_keys.json; also return rebuilt UTXO state if valid."""
        if not self.chain_path.is_file():
            return {
                "ok": False,
                "status": "CHAIN_INTEGRITY_BROKEN",
                "broken_height": 0,
                "reason": "账本文件 chain.jsonl 不存在",
            }, None

        pub_keys = self._load_public_keys()
        mint_pub = pub_keys.get(TREASURY_ACCOUNT, "")
        if not mint_pub:
            return {
                "ok": False,
                "status": "CHAIN_INTEGRITY_BROKEN",
                "broken_height": 0,
                "reason": "公钥账本 public_keys.json 缺少铸币局公钥",
            }, None

        active_utxos: Dict[str, Dict[str, Any]] = {}
        spent_nullifiers: Dict[str, Dict[str, Any]] = {}
        expected_prev_hash = "0" * 64
        last_block_hash = "0" * 64
        block_count = 0

        raw_lines = self.chain_path.read_text(encoding="utf-8").splitlines()
        for line_idx, raw in enumerate(raw_lines):
            if not raw.strip():
                continue
            try:
                block = json.loads(raw)
            except Exception as exc:
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": block_count,
                    "reason": f"第 {line_idx + 1} 行 JSON 解析失败: {exc}",
                }, None

            height = block.get("height")
            if height != block_count:
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": block_count,
                    "reason": f"区块高度不连续：期望 {block_count}，实际 {height}",
                }, None

            if block.get("prev_hash") != expected_prev_hash:
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": "prev_hash 断链",
                }, None

            tx = block.get("tx") or {}
            tx_core = tx.get("tx_core") or {}
            tx_id = tx.get("tx_id", "")
            calc_tx_id = _sha256_hex(_canonical_bytes(tx_core))
            if calc_tx_id != tx_id:
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": f"区块 {height} 交易内容被篡改（tx_id 校验失败）",
                }, None

            sender = tx_core.get("sender", "")
            sender_pub = pub_keys.get(sender, "")
            if not sender_pub or not ed25519.verify_hex(sender_pub, _canonical_bytes(tx_core), str(tx.get("sender_sig", ""))):
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": f"区块 {height} 付款人 {sender} 的 Ed25519 sender_sig 验签失败",
                }, None

            calc_block_hash = _sha256_hex(_canonical_bytes(_block_hash_payload(block)))
            if calc_block_hash != block.get("block_hash"):
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": f"区块 {height} block_hash 校验失败",
                }, None

            if not ed25519.verify_hex(mint_pub, calc_block_hash.encode("ascii"), str(block.get("seal_sig", ""))):
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": f"区块 {height} 铸币局 Ed25519 seal_sig 验签失败",
                }, None

            # Verify inputs and outputs
            tx_type = tx_core.get("tx_type", "")
            inputs = list(tx_core.get("inputs", []))
            outputs = list(tx.get("outputs", []))
            core_outputs = list(tx_core.get("outputs", []))
            if len(outputs) != len(core_outputs):
                return {
                    "ok": False,
                    "status": "CHAIN_INTEGRITY_BROKEN",
                    "broken_height": height,
                    "reason": f"区块 {height} 输出数量与 tx_core 不一致",
                }, None

            input_sum = 0
            for uid in inputs:
                if uid in spent_nullifiers:
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 检测到双花输入 {uid}",
                    }, None
                if uid not in active_utxos:
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 引用了不存在的输入 {uid}",
                    }, None
                u = active_utxos.pop(uid)
                if u["owner"] != sender:
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 输入 {uid} 归属 {u['owner']} 与付款人 {sender} 不符",
                    }, None
                input_sum += int(u["amount"])
                spent_nullifiers[uid] = {
                    "spent_in_tx": tx_id,
                    "spent_at": block["timestamp"],
                    "spent_by": sender,
                    "amount": u["amount"],
                    "owner": u["owner"],
                }

            output_sum = 0
            for idx, (note, co) in enumerate(zip(outputs, core_outputs)):
                if (
                    note.get("owner") != co.get("owner")
                    or int(note.get("amount", -1)) != int(co.get("amount", -2))
                    or note.get("tx_id") != tx_id
                    or note.get("output_index") != idx
                ):
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 第 {idx} 项输出与 tx_core 不一致",
                    }, None
                if not ed25519.verify_hex(mint_pub, _canonical_bytes(_note_signing_payload(note)), str(note.get("mint_sig", ""))):
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 输出 {note.get('utxo_id')} 的 Ed25519 mint_sig 验签失败",
                    }, None
                amt = int(note["amount"])
                if amt <= 0:
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 输出金额非法: {amt}",
                    }, None
                output_sum += amt
                wdir = self._wallet_dir(note["owner"])
                fpath = wdir / _mny_filename(tx_id, idx, amt)
                active_utxos[note["utxo_id"]] = {
                    "utxo_id": note["utxo_id"],
                    "tx_id": note["tx_id"],
                    "output_index": note["output_index"],
                    "block_height": note["block_height"],
                    "owner": note["owner"],
                    "amount": amt,
                    "issued_at": note["issued_at"],
                    "memo": note["memo"],
                    "mint_sig": note["mint_sig"],
                    "file_path": str(fpath),
                }

            if tx_type not in ("genesis", "mint"):
                if input_sum != output_sum:
                    return {
                        "ok": False,
                        "status": "CHAIN_INTEGRITY_BROKEN",
                        "broken_height": height,
                        "reason": f"区块 {height} 输入输出金额不守恒（in={input_sum}, out={output_sum}）",
                    }, None

            expected_prev_hash = calc_block_hash
            last_block_hash = calc_block_hash
            block_count += 1

        if block_count == 0:
            return {
                "ok": False,
                "status": "CHAIN_INTEGRITY_BROKEN",
                "broken_height": 0,
                "reason": "账本 chain.jsonl 为空",
            }, None

        total_supply = sum(int(u["amount"]) for u in active_utxos.values())
        rebuilt_state = {
            "version": "1.0",
            "currency": CURRENCY_NAME,
            "height": block_count - 1,
            "last_block_hash": last_block_hash,
            "active_utxos": active_utxos,
            "spent_nullifiers": spent_nullifiers,
            "onboarded_accounts": sorted(
                {
                    u["owner"]
                    for u in active_utxos.values()
                    if u["owner"] not in (TREASURY_ACCOUNT, COMMANDER_ACCOUNT)
                }
            ),
            "updated_at": now_iso(),
        }
        return {
            "ok": True,
            "status": "VALID",
            "currency": CURRENCY_NAME,
            "block_count": block_count,
            "height": block_count - 1,
            "last_block_hash": last_block_hash,
            "total_supply": total_supply,
            "active_utxo_count": len(active_utxos),
            "spent_count": len(spent_nullifiers),
        }, rebuilt_state

    def verify_chain(self, conversation_id: Optional[str] = None) -> Dict[str, Any]:
        if conversation_id is not None:
            blocked = self.home_mgr._require_chat_mode(conversation_id, "verify_chain")
            if blocked:
                return blocked
        with self._ledger_locked():
            report, _ = self._verify_chain_unlocked()
            return report

    def rebuild_utxo_state(self) -> Dict[str, Any]:
        with self._ledger_locked():
            report, rebuilt = self._verify_chain_unlocked()
            if not report.get("ok") or rebuilt is None:
                return report
            existing = self._load_utxo_state()
            merged_onboarded = sorted(set(existing.get("onboarded_accounts", [])) | set(rebuilt["onboarded_accounts"]))
            rebuilt["onboarded_accounts"] = merged_onboarded
            self._save_utxo_state(rebuilt)
            report["rebuilt"] = True
            return report

    # ---------------- Wallet, Transfer & Consolidate ----------------

    def wallet_summary(
        self,
        owner: str,
        conversation_id: Optional[str] = None,
        include_history: bool = True,
        history_limit: int = 20,
    ) -> Dict[str, Any]:
        blocked = self.home_mgr._require_chat_mode(conversation_id, "wallet_summary")
        if blocked:
            return blocked

        owner_c = resolve_account_name(owner)
        self.ensure_genesis()

        with self._ledger_locked():
            state = self._load_utxo_state()
            pub_keys = self._load_public_keys()
            self._maybe_onboard_doll_unlocked(owner_c, state)

            utxos = self._account_utxos_unlocked(state, owner_c)
            balance = sum(int(u["amount"]) for u in utxos)
            wdir = self._wallet_dir(owner_c)

            anomalies: List[Dict[str, Any]] = []
            if wdir.is_dir():
                for fp in sorted(wdir.iterdir(), key=lambda p: p.name):
                    if not fp.is_file() or fp.name.startswith("."):
                        continue
                    v = self._verify_mny_unlocked(fp, state, pub_keys, expected_owner=owner_c)
                    if not v.get("valid"):
                        anomalies.append(
                            {
                                "file": fp.name,
                                "file_path": str(fp),
                                "status": v["status"],
                                "message": v.get("message", ""),
                            }
                        )

            history: List[Dict[str, Any]] = []
            if include_history:
                for blk in reversed(self._read_chain_blocks()):
                    tx = blk.get("tx", {})
                    core = tx.get("tx_core", {})
                    outputs = core.get("outputs", [])
                    involved_out = [o for o in outputs if o.get("owner") == owner_c]
                    if core.get("sender") == owner_c or core.get("recipient") == owner_c or involved_out:
                        history.append(
                            {
                                "height": blk["height"],
                                "timestamp": blk["timestamp"],
                                "tx_id": tx["tx_id"],
                                "tx_type": core.get("tx_type"),
                                "sender": core.get("sender"),
                                "recipient": core.get("recipient"),
                                "amount": core.get("amount"),
                                "memo": core.get("memo", ""),
                            }
                        )
                        if len(history) >= history_limit:
                            break

            quota_alert = None
            if self.home_mgr.quota_alert_path.is_file():
                try:
                    qa = json.loads(self.home_mgr.quota_alert_path.read_text(encoding="utf-8"))
                    if qa.get("level", "normal") != "normal":
                        quota_alert = qa
                except Exception:
                    pass

            res: Dict[str, Any] = {
                "ok": True,
                "owner": owner_c,
                "currency": CURRENCY_NAME,
                "balance": balance,
                "utxo_count": len(utxos),
                "utxos": utxos,
                "wallet_dir": str(wdir),
                "public_key": pub_keys.get(owner_c),
                "anomalies": anomalies,
                "storage_alert": quota_alert,
            }
            if include_history:
                res["recent_history"] = history
            return res

    def transfer(
        self,
        sender: str,
        recipient: str,
        amount: int,
        memo: str = "",
        conversation_id: Optional[str] = None,
        _bypass_chat_mode: bool = False,
        _tx_type: str = "transfer",
    ) -> Dict[str, Any]:
        if not _bypass_chat_mode:
            blocked = self.home_mgr._require_chat_mode(conversation_id, "transfer")
            if blocked:
                return blocked

        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            return {
                "ok": False,
                "error": "INVALID_AMOUNT",
                "message": f"转账金额必须为正整数（收到: {amount!r}）。",
            }

        sender_c = resolve_account_name(sender)
        recipient_c = resolve_account_name(recipient)
        if sender_c == recipient_c and _tx_type != "consolidate":
            return {
                "ok": False,
                "error": "SELF_TRANSFER_USE_CONSOLIDATE",
                "message": "付款人与收款人相同；如需整理零钱请使用 consolidate 操作。",
            }

        self.ensure_genesis()

        with self._ledger_locked():
            state = self._load_utxo_state()
            self._maybe_onboard_doll_unlocked(sender_c, state)
            self._maybe_onboard_doll_unlocked(recipient_c, state)

            selected, selected_total = self._select_utxos_unlocked(state, sender_c, amount)
            if selected_total < amount:
                return {
                    "ok": False,
                    "error": "INSUFFICIENT_FUNDS",
                    "sender": sender_c,
                    "recipient": recipient_c,
                    "required": amount,
                    "balance": self._account_balance_unlocked(state, sender_c),
                    "currency": CURRENCY_NAME,
                    "message": f"{sender_c} 余额不足（当前 {self._account_balance_unlocked(state, sender_c)} {CURRENCY_NAME}，需要 {amount} {CURRENCY_NAME}）。",
                }

            ok, quota_or_err = self.home_mgr._guard_write(2048)
            if not ok:
                return quota_or_err

            change = selected_total - amount
            output_specs: List[Tuple[str, int]] = [(recipient_c, amount)]
            if change > 0:
                output_specs.append((sender_c, change))

            block, notes, created_files = self._build_and_commit_tx_unlocked(
                state=state,
                tx_type=_tx_type,
                sender=sender_c,
                recipient=recipient_c,
                amount=amount,
                input_utxo_ids=[u["utxo_id"] for u in selected],
                output_specs=output_specs,
                memo=memo or f"{sender_c} 向 {recipient_c} 转账",
            )

            # Notify doll recipient via mailbox & visitor_log
            if recipient_c not in (TREASURY_ACCOUNT, COMMANDER_ACCOUNT) and recipient_c != sender_c:
                r_info = self.home_mgr.ensure_home(recipient_c)
                r_path = Path(r_info["home_path"])
                self.home_mgr._append_jsonl(
                    r_path / "lounge/mailbox.jsonl",
                    {
                        "timestamp": block["timestamp"],
                        "from": sender_c,
                        "type": "transfer",
                        "amount": amount,
                        "currency": CURRENCY_NAME,
                        "tx_id": block["tx"]["tx_id"],
                        "memo": memo or f"{sender_c} 向 {recipient_c} 转账",
                        "message": f"[到账通知] 收到来自 {sender_c} 的 {amount} {CURRENCY_NAME}（备注：{memo or '无'}，tx: {block['tx']['tx_id'][:12]}）",
                        "read": False,
                    },
                )
                self.home_mgr._log_visit(
                    r_path,
                    sender_c,
                    action="transfer_received",
                    area="wallet",
                    result="ALLOWED",
                    detail=f"转入 {amount} {CURRENCY_NAME}（tx: {block['tx']['tx_id'][:12]}）",
                )

            return {
                "ok": True,
                "tx_id": block["tx"]["tx_id"],
                "block_height": block["height"],
                "block_hash": block["block_hash"],
                "tx_type": _tx_type,
                "sender": sender_c,
                "recipient": recipient_c,
                "amount": amount,
                "change": change,
                "currency": CURRENCY_NAME,
                "memo": memo or f"{sender_c} 向 {recipient_c} 转账",
                "spent_utxos": [u["utxo_id"] for u in selected],
                "created_utxos": [n["utxo_id"] for n in notes],
                "created_files": created_files,
                "sender_balance": self._account_balance_unlocked(state, sender_c),
                "recipient_balance": self._account_balance_unlocked(state, recipient_c),
                "quota": quota_or_err,
            }

    def consolidate(self, owner: str, conversation_id: Optional[str] = None) -> Dict[str, Any]:
        blocked = self.home_mgr._require_chat_mode(conversation_id, "consolidate")
        if blocked:
            return blocked

        owner_c = resolve_account_name(owner)
        self.ensure_genesis()

        with self._ledger_locked():
            state = self._load_utxo_state()
            self._maybe_onboard_doll_unlocked(owner_c, state)
            utxos = self._account_utxos_unlocked(state, owner_c)
            if len(utxos) <= 1:
                return {
                    "ok": True,
                    "consolidated": False,
                    "owner": owner_c,
                    "balance": sum(int(u["amount"]) for u in utxos),
                    "utxo_count": len(utxos),
                    "currency": CURRENCY_NAME,
                    "message": "当前活跃钞票不超过 1 张，无需合并。",
                }

            ok, quota_or_err = self.home_mgr._guard_write(2048)
            if not ok:
                return quota_or_err

            total = sum(int(u["amount"]) for u in utxos)
            block, notes, created_files = self._build_and_commit_tx_unlocked(
                state=state,
                tx_type="consolidate",
                sender=owner_c,
                recipient=owner_c,
                amount=total,
                input_utxo_ids=[u["utxo_id"] for u in utxos],
                output_specs=[(owner_c, total)],
                memo=f"合并 {len(utxos)} 张零钱钞票为 1 张 {total} {CURRENCY_NAME}",
            )
            return {
                "ok": True,
                "consolidated": True,
                "owner": owner_c,
                "merged_count": len(utxos),
                "balance": total,
                "utxo_count": 1,
                "currency": CURRENCY_NAME,
                "tx_id": block["tx"]["tx_id"],
                "block_height": block["height"],
                "created_files": created_files,
                "quota": quota_or_err,
            }

    # ---------------- Treasury Mint / Budget ----------------

    def mint_or_budget(
        self,
        actor: str,
        recipient: str,
        amount: int,
        memo: str = "",
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        blocked = self.home_mgr._require_chat_mode(conversation_id, "mint_or_budget")
        if blocked:
            return blocked

        actor_c = resolve_account_name(actor)
        if actor_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
            return {
                "ok": False,
                "error": "UNAUTHORIZED_MINT",
                "message": f"仅 {COMMANDER_ACCOUNT} 或 {TREASURY_ACCOUNT} 有权执行国库拨款或审计增发（当前操作者: {actor_c}）。",
            }
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            return {"ok": False, "error": "INVALID_AMOUNT", "message": f"拨款金额必须为正整数（收到: {amount!r}）。"}

        recipient_c = resolve_account_name(recipient)
        self.ensure_genesis()

        with self._ledger_locked():
            state = self._load_utxo_state()
            self._maybe_onboard_doll_unlocked(recipient_c, state)
            treasury_bal = self._account_balance_unlocked(state, TREASURY_ACCOUNT)

            if treasury_bal >= amount and recipient_c != TREASURY_ACCOUNT:
                selected, total = self._select_utxos_unlocked(state, TREASURY_ACCOUNT, amount)
                ok, quota_or_err = self.home_mgr._guard_write(2048)
                if not ok:
                    return quota_or_err
                outputs: List[Tuple[str, int]] = [(recipient_c, amount)]
                change = total - amount
                if change > 0:
                    outputs.append((TREASURY_ACCOUNT, change))
                block, notes, created_files = self._build_and_commit_tx_unlocked(
                    state=state,
                    tx_type="budget",
                    sender=TREASURY_ACCOUNT,
                    recipient=recipient_c,
                    amount=amount,
                    input_utxo_ids=[u["utxo_id"] for u in selected],
                    output_specs=outputs,
                    memo=memo or f"国库拨款（审批人：{actor_c}）",
                )
                return {
                    "ok": True,
                    "mode": "treasury_budget",
                    "actor": actor_c,
                    "recipient": recipient_c,
                    "amount": amount,
                    "currency": CURRENCY_NAME,
                    "tx_id": block["tx"]["tx_id"],
                    "block_height": block["height"],
                    "created_files": created_files,
                    "recipient_balance": self._account_balance_unlocked(state, recipient_c),
                    "treasury_balance": self._account_balance_unlocked(state, TREASURY_ACCOUNT),
                    "quota": quota_or_err,
                }

            # Audited mint when treasury insufficient or minting directly to treasury
            ok, quota_or_err = self.home_mgr._guard_write(2048)
            if not ok:
                return quota_or_err
            block, notes, created_files = self._build_and_commit_tx_unlocked(
                state=state,
                tx_type="mint",
                sender=TREASURY_ACCOUNT,
                recipient=recipient_c,
                amount=amount,
                input_utxo_ids=[],
                output_specs=[(recipient_c, amount)],
                memo=memo or f"审计增发（审批人：{actor_c}）",
            )
            return {
                "ok": True,
                "mode": "audited_mint",
                "actor": actor_c,
                "recipient": recipient_c,
                "amount": amount,
                "currency": CURRENCY_NAME,
                "tx_id": block["tx"]["tx_id"],
                "block_height": block["height"],
                "created_files": created_files,
                "recipient_balance": self._account_balance_unlocked(state, recipient_c),
                "treasury_balance": self._account_balance_unlocked(state, TREASURY_ACCOUNT),
                "quota": quota_or_err,
            }

    # ---------------- Logistics Shop ----------------

    def shop_list(self, conversation_id: Optional[str] = None) -> Dict[str, Any]:
        if conversation_id is not None:
            blocked = self.home_mgr._require_chat_mode(conversation_id, "shop_list")
            if blocked:
                return blocked
        self.home_mgr.init_public_area()
        if not self.shop_path.is_file():
            ensure_default_shop_catalog(self.shop_path)
            self.home_mgr.reg.maybe_seal_doc(self.shop_path, immutable=False)
        catalog = json.loads(self.shop_path.read_text(encoding="utf-8"))
        return {
            "ok": True,
            "shop_path": str(self.shop_path),
            "currency": CURRENCY_NAME,
            "items": catalog.get("items", []),
        }

    def shop_buy(
        self,
        buyer: str,
        item_id: str,
        quantity: int = 1,
        gift_to: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        blocked = self.home_mgr._require_chat_mode(conversation_id, "shop_buy")
        if blocked:
            return blocked

        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            return {"ok": False, "error": "INVALID_QUANTITY", "message": f"购买数量必须为正整数（收到: {quantity!r}）。"}

        self.home_mgr.init_public_area()
        if not self.shop_path.is_file():
            ensure_default_shop_catalog(self.shop_path)
            self.home_mgr.reg.maybe_seal_doc(self.shop_path, immutable=False)
        catalog = json.loads(self.shop_path.read_text(encoding="utf-8"))
        item_spec = None
        for entry in catalog.get("items", []):
            if entry.get("item_id") == item_id or entry.get("name") == item_id:
                item_spec = entry
                break
        if item_spec is None:
            return {"ok": False, "error": "ITEM_NOT_IN_SHOP", "message": f"后勤商店未找到商品: {item_id}"}

        buyer_c = resolve_account_name(buyer)
        target_c = resolve_account_name(gift_to) if gift_to else buyer_c
        unit_price = int(item_spec["price"])
        total_cost = unit_price * quantity

        memo = (
            f"后勤商店购买赠礼：{item_spec['name']} x{quantity}（赠予 {target_c}）"
            if gift_to
            else f"后勤商店购买：{item_spec['name']} x{quantity}"
        )
        tx_res = self.transfer(
            sender=buyer_c,
            recipient=TREASURY_ACCOUNT,
            amount=total_cost,
            memo=memo,
            conversation_id=conversation_id,
            _tx_type="shop_buy",
        )
        if not tx_res.get("ok"):
            return tx_res

        # Deliver physical .objct item
        item_payload = {
            "name": item_spec["name"],
            "item_id": item_spec["item_id"],
            "category": item_spec.get("category", "item"),
            "description": item_spec.get("description", ""),
            "owner": target_c,
            "from": buyer_c if gift_to else TREASURY_ACCOUNT,
            "purchased_by": buyer_c,
            "unit_price": unit_price,
            "total_cost": total_cost,
            "currency": CURRENCY_NAME,
            "tx_id": tx_res["tx_id"],
            "quantity": quantity,
            "tags": list(item_spec.get("tags", [])) + (["后勤商店", "赠礼"] if gift_to else ["后勤商店"]),
            "created_at": now_iso(),
            "note": item_spec.get("note", "购自格里芬公共区后勤商店。"),
        }

        if target_c == COMMANDER_ACCOUNT:
            dest_dir = self.commander_office_dir / "locker" / "礼物盒"
        else:
            t_info = self.home_mgr.ensure_home(target_c)
            t_path = Path(t_info["home_path"])
            if gift_to and target_c != buyer_c:
                dest_dir = t_path / "lounge" / "礼物篮"
            else:
                dest_dir = t_path / "locker" / "礼物盒"

        dest_dir.mkdir(parents=True, exist_ok=True)
        self.home_mgr.reg.maybe_seal_dir(dest_dir, owner=target_c)
        base_fname = f"{item_spec['name']}{ITEM_EXT}"
        item_path = dest_dir / base_fname
        if item_path.exists():
            item_path = dest_dir / f"{item_spec['name']}_{tx_res['tx_id'][:8]}{ITEM_EXT}"

        serialized = json.dumps(item_payload, ensure_ascii=False, indent=2) + "\n"
        ok, quota_or_err = self.home_mgr._guard_write(len(serialized.encode("utf-8")))
        if not ok:
            return quota_or_err
        _atomic_write_text(item_path, serialized)
        self.home_mgr.reg.maybe_seal_objct(item_path, owner=target_c, origin="SHOP", event="SHOP_BUY", holder=target_c)

        if gift_to and target_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT) and target_c != buyer_c:
            t_path = Path(self.home_mgr.ensure_home(target_c)["home_path"])
            self.home_mgr._log_visit(
                t_path,
                buyer_c,
                action="shop_gift",
                area="lounge/礼物篮",
                result="ALLOWED",
                detail=f"从后勤商店购买并赠予 {item_spec['name']} x{quantity}",
            )
            self.home_mgr._append_jsonl(
                t_path / "lounge/mailbox.jsonl",
                {
                    "timestamp": now_iso(),
                    "from": buyer_c,
                    "type": "shop_gift",
                    "message": f"{buyer_c} 在后勤商店为你购买了「{item_spec['name']}」x{quantity}，已放入客厅礼物篮。",
                    "item_path": str(item_path),
                    "read": False,
                },
            )

        return {
            "ok": True,
            "buyer": buyer_c,
            "recipient": target_c,
            "item_id": item_spec["item_id"],
            "item_name": item_spec["name"],
            "quantity": quantity,
            "total_cost": total_cost,
            "currency": CURRENCY_NAME,
            "item_path": str(item_path),
            "item": item_payload,
            "tx_id": tx_res["tx_id"],
            "block_height": tx_res["block_height"],
            "buyer_balance": tx_res["sender_balance"],
            "treasury_balance": tx_res["recipient_balance"],
            "quota": quota_or_err,
        }

    def shop_sell(
        self,
        seller: str,
        item_path: str,
        payout_amount: int,
        memo: str = "",
        conversation_id: Optional[str] = None,
        _bypass_chat_mode: bool = False,
    ) -> Dict[str, Any]:
        """Atomically verify & recycle seller's .objct item and pay out .mny from treasury (NO auto-mint).

        Maintains strict lock ordering: .ledger.lock -> .registry.lock.
        """
        if not _bypass_chat_mode:
            blocked = self.home_mgr._require_chat_mode(conversation_id, "shop_sell")
            if blocked:
                return blocked

        if isinstance(payout_amount, bool) or not isinstance(payout_amount, int) or payout_amount <= 0:
            return {
                "ok": False,
                "error": "INVALID_AMOUNT",
                "message": f"回收兑付金额必须为正整数（收到: {payout_amount!r}）。",
            }

        seller_c = resolve_account_name(seller)
        if seller_c == TREASURY_ACCOUNT:
            return {
                "ok": False,
                "error": "INVALID_SELLER",
                "message": "国库账户不能向自己出售物品。",
            }

        item_p = Path(item_path).resolve()
        root_res = self.home_mgr.root.resolve()
        if root_res not in item_p.parents or not item_p.is_file() or not item_p.name.endswith(ITEM_EXT):
            return {
                "ok": False,
                "error": "INVALID_ITEM_PATH",
                "item_path": str(item_path),
                "message": f"无效的 .objct 物品路径: {item_path}",
            }

        self.ensure_genesis()

        with self._ledger_locked():
            # 1. Registry uniqueness & Ed25519 signature verification (.ledger.lock -> .registry.lock)
            ver = self.home_mgr.reg.verify_objct_file(item_p)
            if not ver.get("ok"):
                return {
                    "ok": False,
                    "error": ver.get("error", "INVALID_OR_UNREGISTERED_OBJCT"),
                    "item_path": str(item_p),
                    "message": ver.get("message", "物品未通过唯一性验签，拒绝回收。"),
                }
            obj = ver["obj"]

            # 2. Verify seller owns the .objct
            obj_owner_raw = obj.get("owner")
            obj_owner_c = resolve_account_name(str(obj_owner_raw)) if obj_owner_raw else None
            if obj_owner_c and obj_owner_c != seller_c:
                return {
                    "ok": False,
                    "error": "NOT_ITEM_OWNER",
                    "seller": seller_c,
                    "item_owner": obj_owner_c,
                    "message": f"该物品归属于 {obj_owner_c}，{seller_c} 无权出售。",
                }
            # Also verify path is inside seller's home/office if owner was absent
            if not obj_owner_c:
                if seller_c == COMMANDER_ACCOUNT:
                    expected_dir = self.commander_office_dir.resolve()
                else:
                    expected_dir = Path(self.home_mgr.ensure_home(seller_c)["home_path"]).resolve()
                if expected_dir not in item_p.parents:
                    return {
                        "ok": False,
                        "error": "NOT_ITEM_OWNER",
                        "seller": seller_c,
                        "message": f"物品不在 {seller_c} 的名下目录内，拒绝回收。",
                    }

            # 3. Strict treasury balance check (NO auto-mint!)
            state = self._load_utxo_state()
            self._maybe_onboard_doll_unlocked(seller_c, state)
            treasury_bal = self._account_balance_unlocked(state, TREASURY_ACCOUNT)
            if treasury_bal < payout_amount:
                return {
                    "ok": False,
                    "error": "TREASURY_INSUFFICIENT",
                    "seller": seller_c,
                    "required": payout_amount,
                    "treasury_balance": treasury_bal,
                    "currency": CURRENCY_NAME,
                    "item_untouched": True,
                    "message": (
                        f"格里芬后勤国库现金不足（当前余额 {treasury_bal} {CURRENCY_NAME}，"
                        f"需兑付 {payout_amount} {CURRENCY_NAME}），已暂缓回收，您的物品完好保留。"
                    ),
                }

            selected, selected_total = self._select_utxos_unlocked(state, TREASURY_ACCOUNT, payout_amount)
            if selected_total < payout_amount:
                return {
                    "ok": False,
                    "error": "TREASURY_INSUFFICIENT",
                    "seller": seller_c,
                    "required": payout_amount,
                    "treasury_balance": treasury_bal,
                    "currency": CURRENCY_NAME,
                    "item_untouched": True,
                    "message": "国库可用票据不足，已暂缓回收，您的物品完好保留。",
                }

            ok, quota_or_err = self.home_mgr._guard_write(2048)
            if not ok:
                return quota_or_err

            # 4. Atomically burn .objct and remove from registry, then pay out from treasury
            asset_id = obj.get("asset_id")
            item_name = str(obj.get("name") or item_p.stem)
            item_p.unlink()
            self.home_mgr.reg.maybe_remove_objct(item_p, asset_id=asset_id, event="SHOP_SELL")

            change = selected_total - payout_amount
            output_specs: List[Tuple[str, int]] = [(seller_c, payout_amount)]
            if change > 0:
                output_specs.append((TREASURY_ACCOUNT, change))

            sell_memo = memo or f"后勤商店回收：{item_name}（兑付 {payout_amount} {CURRENCY_NAME}）"
            block, notes, created_files = self._build_and_commit_tx_unlocked(
                state=state,
                tx_type="shop_sell",
                sender=TREASURY_ACCOUNT,
                recipient=seller_c,
                amount=payout_amount,
                input_utxo_ids=[u["utxo_id"] for u in selected],
                output_specs=output_specs,
                memo=sell_memo,
            )

            return {
                "ok": True,
                "seller": seller_c,
                "item_name": item_name,
                "item_id": obj.get("item_id"),
                "asset_id": asset_id,
                "sold_item_path": str(item_p),
                "payout_amount": payout_amount,
                "currency": CURRENCY_NAME,
                "memo": sell_memo,
                "tx_id": block["tx"]["tx_id"],
                "block_height": block["height"],
                "created_files": created_files,
                "seller_balance": self._account_balance_unlocked(state, seller_c),
                "treasury_balance": self._account_balance_unlocked(state, TREASURY_ACCOUNT),
                "quota": quota_or_err,
            }

    # ---------------- Work Mode One-Way Reward ----------------

    def issue_work_reward(
        self,
        character: str,
        conversation_id: str,
        amount: int = DEFAULT_WORK_REWARD_AMOUNT,
        memo: str = "",
    ) -> Dict[str, Any]:
        """工作模式单向发薪入口：由格里芬后勤向指挥官与当班人形各发一笔采购币，绝不返回任何家目录隐私。"""
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            return {"ok": False, "error": "INVALID_AMOUNT"}

        char_c = resolve_account_name(character)
        reward_memo = memo or f"工作模式会话纪要津贴（{conversation_id}）"
        self.ensure_genesis()

        tx_ids: List[str] = []
        r1 = self.transfer(
            sender=TREASURY_ACCOUNT,
            recipient=COMMANDER_ACCOUNT,
            amount=amount,
            memo=reward_memo,
            conversation_id=conversation_id,
            _bypass_chat_mode=True,
            _tx_type="work_reward",
        )
        if not r1.get("ok"):
            return {"ok": False, "error": r1.get("error", "REWARD_FAILED")}
        tx_ids.append(r1["tx_id"])

        if char_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
            r2 = self.transfer(
                sender=TREASURY_ACCOUNT,
                recipient=char_c,
                amount=amount,
                memo=reward_memo,
                conversation_id=conversation_id,
                _bypass_chat_mode=True,
                _tx_type="work_reward",
            )
            if not r2.get("ok"):
                return {"ok": False, "error": r2.get("error", "REWARD_FAILED"), "partial_tx_ids": tx_ids}
            tx_ids.append(r2["tx_id"])

        # Strictly one-way receipt: zero balances, zero UTXOs, zero private data
        return {
            "ok": True,
            "rewarded": True,
            "currency": CURRENCY_NAME,
            "amount_each": amount,
            "recipients": [COMMANDER_ACCOUNT] + ([char_c] if char_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT) else []),
            "tx_ids": tx_ids,
        }


# ---------------- CLI Entrypoint ----------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="格里芬采购币（.mny）经济引擎 CLI")
    p.add_argument("--root", type=Path, default=None)
    p.add_argument("--state", type=Path, default=None)
    p.add_argument("--keys-dir", type=Path, default=None)
    p.add_argument("--session", type=str, default=None)

    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("genesis", help="幂等初始化创世区块与初始采购币")
    sub.add_parser("verify-chain", help="审计整条 chain.jsonl 哈希链与 Ed25519 签名")
    sub.add_parser("rebuild-state", help="从 chain.jsonl 重建 utxo_state.json")

    p_w = sub.add_parser("wallet", help="查看账户钱包与余额")
    p_w.add_argument("--owner", required=True)
    p_w.add_argument("--consolidate", action="store_true")

    p_tx = sub.add_parser("transfer", help="点对点转账")
    p_tx.add_argument("--from", dest="sender", required=True)
    p_tx.add_argument("--to", dest="recipient", required=True)
    p_tx.add_argument("--amount", type=int, required=True)
    p_tx.add_argument("--memo", default="")

    p_vf = sub.add_parser("verify-mny", help="检验单张 .mny 票据真伪")
    p_vf.add_argument("--file", required=True)
    p_vf.add_argument("--owner", default=None)

    p_shop = sub.add_parser("shop", help="查看或购买后勤商店商品")
    p_shop.add_argument("--buy", default=None, help="商品 item_id")
    p_shop.add_argument("--buyer", default="指挥官")
    p_shop.add_argument("--qty", type=int, default=1)
    p_shop.add_argument("--gift-to", default=None)
    return p


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    econ = GriffinEconomyManager(griffin_root=args.root, state_path=args.state, keys_dir=args.keys_dir)
    if args.cmd == "genesis":
        res = econ.ensure_genesis()
    elif args.cmd == "verify-chain":
        res = econ.verify_chain()
    elif args.cmd == "rebuild-state":
        res = econ.rebuild_utxo_state()
    elif args.cmd == "wallet":
        res = econ.consolidate(args.owner, conversation_id=args.session) if args.consolidate else econ.wallet_summary(args.owner, conversation_id=args.session)
    elif args.cmd == "transfer":
        res = econ.transfer(args.sender, args.recipient, args.amount, memo=args.memo, conversation_id=args.session)
    elif args.cmd == "verify-mny":
        res = econ.verify_mny(args.file, expected_owner=args.owner)
    elif args.cmd == "shop":
        if args.buy:
            res = econ.shop_buy(args.buyer, args.buy, quantity=args.qty, gift_to=args.gift_to, conversation_id=args.session)
        else:
            res = econ.shop_list()
    else:
        return 2

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
