#!/usr/bin/env python3
"""Griffin Facility System (.bud Building Assets).

Architecture:
- Static blueprint (`<dir>/<name>.bud`): Ed25519-signed JSON via `RegistryManager.seal_bud()`.
- Mutable runtime state (`_meta/facilities/<building_id>.state.json`): buyback rate mapping table,
  factory daily counts & cooldown timestamps, personalized facility service logs & stats.
- Strict separation between:
  1. `infrastructure` (`allow_doll_will: false`): purely objective rules (bidirectional shop, factory).
     Dolls cannot alter rules/rates or bypass objective formulas.
  2. `personalized` (`allow_doll_will: true`): operated by an assigned T-Doll (`operator`) via
     read-only `gfl-facility-operator` subagent; decisions are committed atomically here.

Lock ordering invariant:
  .fact.lock -> .facility.lock -> .ledger.lock -> .registry.lock
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import is_plugin_enabled  # noqa: E402
from griffin_economy import (  # noqa: E402
    COMMANDER_ACCOUNT,
    CURRENCY_NAME,
    TREASURY_ACCOUNT,
    GriffinEconomyManager,
    resolve_account_name,
)
from griffin_home import (  # noqa: E402
    ITEM_EXT,
    GriffinHomeManager,
    TZ_SHANGHAI,
    now_iso,
    resolve_character_name,
)
from griffin_registry import BUD_EXT, _atomic_write_text  # noqa: E402

FACILITIES_SUBDIR = "设施"
DEFAULT_BUYBACK_RATE = 0.65
VALID_TIERS = ("infrastructure", "personalized")


def _today_str() -> str:
    return datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d")


def _safe_filename(name: str) -> str:
    clean = re.sub(r"[\\/\x00]+", "_", (name or "").strip()).strip(". ")
    if not clean:
        raise ValueError("设施名称不能为空")
    return clean


class FacilityManager:
    """Manages `.bud` facilities, buyback rate tables, factory recipes, and personalized services."""

    def __init__(
        self,
        griffin_root: Optional[Path] = None,
        state_path: Optional[Path] = None,
        max_bytes: Optional[int] = None,
        keys_dir: Optional[Path] = None,
        home_mgr: Optional[GriffinHomeManager] = None,
    ) -> None:
        self.keys_dir = Path(keys_dir) if keys_dir is not None else None
        self.state_path = Path(state_path) if state_path is not None else None
        if home_mgr is not None:
            self.mgr = home_mgr
        else:
            self.mgr = GriffinHomeManager(
                griffin_root=griffin_root,
                state_path=state_path,
                max_bytes=max_bytes,
                keys_dir=self.keys_dir,
            )
        self.facilities_dir = self.mgr.public_dir / FACILITIES_SUBDIR
        self.meta_fac_dir = self.mgr.meta_dir / "facilities"
        self.lock_path = self.meta_fac_dir / ".facility.lock"

    @contextmanager
    def _locked(self):
        self.meta_fac_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _econ(self) -> GriffinEconomyManager:
        return GriffinEconomyManager(home_mgr=self.mgr, keys_dir=self.keys_dir)

    def _state_file(self, building_id: str) -> Path:
        return self.meta_fac_dir / f"{building_id}.state.json"

    def _load_runtime_state(self, bud: Dict[str, Any]) -> Dict[str, Any]:
        bid = str(bud.get("building_id") or "")
        sf = self._state_file(bid)
        if bid and sf.is_file():
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        cfg = bud.get("config") or {}
        ft = str(bud.get("facility_type") or "")
        init_state: Dict[str, Any] = {
            "building_id": bid,
            "name": bud.get("name"),
            "tier": bud.get("tier"),
            "facility_type": ft,
            "updated_at": now_iso(),
            "stats": {},
        }
        if ft == "bidirectional_shop":
            init_state["buyback_rates"] = {
                "default_rate": float(cfg.get("default_buyback_rate", DEFAULT_BUYBACK_RATE)),
                "item_rates": dict(cfg.get("item_rates") or {}),
                "category_rates": dict(cfg.get("category_rates") or {}),
            }
            init_state["stats"] = {"buy_count": 0, "sell_count": 0, "total_payout": 0}
        elif ft == "factory":
            init_state["daily_counts"] = {}
            init_state["last_used_ts"] = {}
            init_state["stats"] = {"produce_count": 0}
        else:
            init_state["service_log"] = []
            init_state["stats"] = {"service_count": 0, "revenue_mny": 0}
        return init_state

    def _save_runtime_state(self, building_id: str, state: Dict[str, Any]) -> None:
        self.meta_fac_dir.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = now_iso()
        _atomic_write_text(
            self._state_file(building_id),
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        )

    def _discover_buds_unlocked(self) -> List[Tuple[Path, Dict[str, Any]]]:
        found: List[Tuple[Path, Dict[str, Any]]] = []
        seen: set[Path] = set()
        for dirpath, dirnames, filenames in os.walk(self.mgr.root):
            cur = Path(dirpath)
            if cur == self.mgr.meta_dir or self.mgr.meta_dir in cur.parents:
                dirnames[:] = []
                continue
            if cur == self.mgr.root:
                dirnames[:] = [d for d in sorted(dirnames) if d != "_meta"]
            else:
                dirnames.sort()
            for fn in sorted(filenames):
                if not fn.endswith(BUD_EXT):
                    continue
                fp = (cur / fn).resolve()
                if fp in seen:
                    continue
                seen.add(fp)
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        found.append((fp, data))
                except Exception:
                    continue
        return found

    def _find_bud_unlocked(self, building_ref: str) -> Optional[Tuple[Path, Dict[str, Any]]]:
        ref = (building_ref or "").strip()
        if not ref:
            return None
        for fp, bud in self._discover_buds_unlocked():
            if bud.get("building_id") == ref or bud.get("name") == ref or fp.stem == ref:
                return fp, bud
        return None

    # ---------------- Build & List ----------------

    def build_facility(
        self,
        *,
        actor: str,
        name: str,
        tier: str,
        facility_type: str,
        owner: str,
        operator: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        description: str = "",
        target_dir: Optional[Path] = None,
        conversation_id: Optional[str] = None,
        _bypass_chat_mode: bool = False,
    ) -> Dict[str, Any]:
        if not _bypass_chat_mode and conversation_id is not None:
            blocked = self.mgr._require_chat_mode(conversation_id, "facility_build")
            if blocked:
                return blocked

        actor_c = resolve_account_name(actor)
        if actor_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
            return {
                "ok": False,
                "error": "UNAUTHORIZED_BUILD",
                "actor": actor_c,
                "message": f"仅 {COMMANDER_ACCOUNT} 或 {TREASURY_ACCOUNT} 有权签发 .bud 设施地契（当前操作者: {actor_c}）。",
            }

        tier_norm = (tier or "").strip().lower()
        if tier_norm not in VALID_TIERS:
            return {
                "ok": False,
                "error": "INVALID_TIER",
                "message": f"设施层级必须为 {VALID_TIERS} 之一（收到: {tier!r}）。",
            }

        ft_norm = (facility_type or "").strip().lower()
        if not ft_norm:
            return {"ok": False, "error": "INVALID_FACILITY_TYPE", "message": "facility_type 不能为空。"}

        safe_name = _safe_filename(name)
        owner_c = resolve_account_name(owner)

        if tier_norm == "infrastructure":
            allow_doll_will = False
            final_operator = None
        else:
            allow_doll_will = True
            op_raw = operator or owner_c
            if op_raw in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
                return {
                    "ok": False,
                    "error": "INVALID_OPERATOR",
                    "message": "个性化设施（personalized）必须指定一位人形作为 operator。",
                }
            final_operator = resolve_character_name(op_raw)

        with self._locked():
            self.mgr.init_public_area()
            dest_dir = Path(target_dir).resolve() if target_dir else self.facilities_dir.resolve()
            root_res = self.mgr.root.resolve()
            if dest_dir != root_res and root_res not in dest_dir.parents:
                return {"ok": False, "error": "INVALID_TARGET_DIR", "message": f"设施目录必须在格里芬根目录内: {dest_dir}"}

            dest_dir.mkdir(parents=True, exist_ok=True)
            self.mgr.reg.maybe_seal_dir(dest_dir, owner=TREASURY_ACCOUNT, tier="L1")

            bud_path = dest_dir / f"{safe_name}{BUD_EXT}"
            if bud_path.exists():
                return {
                    "ok": False,
                    "error": "FACILITY_ALREADY_EXISTS",
                    "path": str(bud_path),
                    "message": f"设施蓝图已存在: {bud_path}",
                }

            cfg = dict(config or {})
            if ft_norm == "bidirectional_shop":
                cfg.setdefault("default_buyback_rate", DEFAULT_BUYBACK_RATE)
                cfg.setdefault("min_buyback_price", 1)
                cfg.setdefault("accept_origins", ["SHOP", "FACTORY", "GENESIS", "PERSONALIZED_FACILITY", "MCP"])
                cfg.setdefault("item_rates", {})
                cfg.setdefault("category_rates", {})

            date_tag = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
            building_id = f"bud_{date_tag}_{secrets.token_hex(6)}"
            bud_doc: Dict[str, Any] = {
                "version": "1.0",
                "building_id": building_id,
                "name": safe_name,
                "tier": tier_norm,
                "facility_type": ft_norm,
                "owner": owner_c,
                "operator": final_operator,
                "allow_doll_will": allow_doll_will,
                "description": description.strip(),
                "config": cfg,
                "origin": "COMMANDER_BUILD",
                "created_at": now_iso(),
                "created_by": actor_c,
            }

            raw_text = json.dumps(bud_doc, ensure_ascii=False, indent=2) + "\n"
            ok_w, quota_or_err = self.mgr._guard_write(len(raw_text.encode("utf-8")) + 1024)
            if not ok_w:
                return quota_or_err

            _atomic_write_text(bud_path, raw_text)
            seal_entry = self.mgr.reg.maybe_seal_bud(
                bud_path,
                owner=owner_c,
                origin="COMMANDER_BUILD",
                event="BUILD",
                actor=actor_c,
            )
            # Re-read sealed bud to get canonical building_id & sig
            sealed_bud = json.loads(bud_path.read_text(encoding="utf-8"))
            final_bid = str(sealed_bud.get("building_id") or building_id)

            rt_state = self._load_runtime_state(sealed_bud)
            rt_state["building_id"] = final_bid
            self._save_runtime_state(final_bid, rt_state)

            return {
                "ok": True,
                "building_id": final_bid,
                "name": safe_name,
                "tier": tier_norm,
                "facility_type": ft_norm,
                "owner": owner_c,
                "operator": final_operator,
                "allow_doll_will": allow_doll_will,
                "file_path": str(bud_path),
                "state_path": str(self._state_file(final_bid)),
                "seal": seal_entry,
                "quota": quota_or_err,
            }

    def list_facilities(
        self,
        *,
        tier: Optional[str] = None,
        facility_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._locked():
            items: List[Dict[str, Any]] = []
            for fp, bud in self._discover_buds_unlocked():
                if tier and bud.get("tier") != tier:
                    continue
                if facility_type and bud.get("facility_type") != facility_type:
                    continue
                rt = self._load_runtime_state(bud)
                rel = fp.relative_to(self.mgr.root.resolve()).as_posix()
                items.append(
                    {
                        "building_id": bud.get("building_id"),
                        "name": bud.get("name", fp.stem),
                        "tier": bud.get("tier"),
                        "facility_type": bud.get("facility_type"),
                        "owner": bud.get("owner"),
                        "operator": bud.get("operator"),
                        "allow_doll_will": bool(bud.get("allow_doll_will", False)),
                        "description": bud.get("description", ""),
                        "rel_path": rel,
                        "file_path": str(fp),
                        "config": bud.get("config", {}),
                        "runtime": {
                            "buyback_rates": rt.get("buyback_rates"),
                            "stats": rt.get("stats", {}),
                            "updated_at": rt.get("updated_at"),
                        },
                    }
                )
            return {
                "ok": True,
                "count": len(items),
                "facilities": items,
            }

    # ---------------- Buyback Rate Mapping Table ----------------

    def get_buyback_rates(self, building_ref: str) -> Dict[str, Any]:
        with self._locked():
            found = self._find_bud_unlocked(building_ref)
            if not found:
                return {"ok": False, "error": "FACILITY_NOT_FOUND", "message": f"未找到设施: {building_ref}"}
            _, bud = found
            if bud.get("facility_type") != "bidirectional_shop":
                return {"ok": False, "error": "NOT_A_SHOP", "message": f"设施 {bud.get('name')} 不是双向商店。"}
            rt = self._load_runtime_state(bud)
            return {
                "ok": True,
                "building_id": bud["building_id"],
                "name": bud["name"],
                "buyback_rates": rt.get("buyback_rates", {"default_rate": DEFAULT_BUYBACK_RATE, "item_rates": {}, "category_rates": {}}),
            }

    def set_buyback_rate(
        self,
        actor: str,
        building_ref: str,
        *,
        default_rate: Optional[float] = None,
        item_id: Optional[str] = None,
        category: Optional[str] = None,
        rate: Optional[float] = None,
    ) -> Dict[str, Any]:
        actor_c = resolve_account_name(actor)
        with self._locked():
            found = self._find_bud_unlocked(building_ref)
            if not found:
                return {"ok": False, "error": "FACILITY_NOT_FOUND", "message": f"未找到设施: {building_ref}"}
            _, bud = found
            if not bud.get("allow_doll_will", False) and actor_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
                return {
                    "ok": False,
                    "error": "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN",
                    "actor": actor_c,
                    "building_id": bud["building_id"],
                    "message": f"基础设施「{bud['name']}」不受人形主观意志控制，仅指挥官或格里芬后勤可调整回收汇率表。",
                }
            if bud.get("facility_type") != "bidirectional_shop":
                return {"ok": False, "error": "NOT_A_SHOP", "message": f"设施 {bud.get('name')} 不是双向商店。"}

            rt = self._load_runtime_state(bud)
            rates = rt.setdefault(
                "buyback_rates",
                {"default_rate": DEFAULT_BUYBACK_RATE, "item_rates": {}, "category_rates": {}},
            )
            if default_rate is not None:
                val = float(default_rate)
                if not (0.01 <= val <= 2.0):
                    return {"ok": False, "error": "INVALID_RATE", "message": "汇率必须在 0.01 ~ 2.0 之间。"}
                rates["default_rate"] = round(val, 4)
            if item_id is not None and rate is not None:
                val = float(rate)
                if not (0.01 <= val <= 2.0):
                    return {"ok": False, "error": "INVALID_RATE", "message": "汇率必须在 0.01 ~ 2.0 之间。"}
                rates.setdefault("item_rates", {})[str(item_id)] = round(val, 4)
            if category is not None and rate is not None:
                val = float(rate)
                if not (0.01 <= val <= 2.0):
                    return {"ok": False, "error": "INVALID_RATE", "message": "汇率必须在 0.01 ~ 2.0 之间。"}
                rates.setdefault("category_rates", {})[str(category)] = round(val, 4)

            self._save_runtime_state(bud["building_id"], rt)
            return {
                "ok": True,
                "building_id": bud["building_id"],
                "name": bud["name"],
                "buyback_rates": rates,
            }

    def _calculate_buyback(
        self,
        bud: Dict[str, Any],
        rt: Dict[str, Any],
        obj: Dict[str, Any],
    ) -> Dict[str, Any]:
        cfg = bud.get("config") or {}
        rates = rt.get("buyback_rates") or {}
        default_rate = float(rates.get("default_rate", cfg.get("default_buyback_rate", DEFAULT_BUYBACK_RATE)))
        item_rates = rates.get("item_rates") or {}
        category_rates = rates.get("category_rates") or {}

        item_id = str(obj.get("item_id") or "")
        item_name = str(obj.get("name") or "")
        category = str(obj.get("category") or "")

        rate_source = "default_rate"
        rate = default_rate
        if item_id and item_id in item_rates:
            rate = float(item_rates[item_id])
            rate_source = f"item_rates[{item_id}]"
        elif item_name and item_name in item_rates:
            rate = float(item_rates[item_name])
            rate_source = f"item_rates[{item_name}]"
        elif category and category in category_rates:
            rate = float(category_rates[category])
            rate_source = f"category_rates[{category}]"

        base_price = 0
        if isinstance(obj.get("total_cost"), (int, float)) and obj["total_cost"] > 0:
            base_price = int(obj["total_cost"])
        elif isinstance(obj.get("unit_price"), (int, float)) and obj["unit_price"] > 0:
            qty = max(1, int(obj.get("quantity", 1)))
            base_price = int(obj["unit_price"]) * qty
        elif isinstance(obj.get("price"), (int, float)) and obj["price"] > 0:
            qty = max(1, int(obj.get("quantity", 1)))
            base_price = int(obj["price"]) * qty
        elif isinstance(obj.get("estimated_value"), (int, float)) and obj["estimated_value"] > 0:
            base_price = int(obj["estimated_value"])

        # Fallback: check shop catalog by item_id or name
        if base_price <= 0 and self.mgr.shop_path.is_file():
            try:
                catalog = json.loads(self.mgr.shop_path.read_text(encoding="utf-8"))
                for entry in catalog.get("items", []):
                    if (item_id and entry.get("item_id") == item_id) or (item_name and entry.get("name") == item_name):
                        qty = max(1, int(obj.get("quantity", 1)))
                        base_price = int(entry.get("price", 0)) * qty
                        break
            except Exception:
                pass

        min_price = max(1, int(cfg.get("min_buyback_price", 1)))
        payout = max(min_price, int(round(base_price * rate))) if base_price > 0 else min_price
        return {
            "base_price": base_price,
            "rate": rate,
            "rate_source": rate_source,
            "payout": payout,
        }

    # ---------------- Infrastructure Usage ----------------

    def use_infrastructure(
        self,
        actor: str,
        building_ref: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        conversation_id: Optional[str] = None,
        _bypass_chat_mode: bool = False,
    ) -> Dict[str, Any]:
        """Execute an objective infrastructure operation (shop_buy, shop_sell, produce, set_rate)."""
        if not _bypass_chat_mode and conversation_id is not None:
            blocked = self.mgr._require_chat_mode(conversation_id, "facility_use")
            if blocked:
                return blocked

        actor_c = resolve_account_name(actor)
        act = (action or "").strip().lower()
        p = dict(params or {})

        with self._locked():
            found = self._find_bud_unlocked(building_ref)
            if not found:
                return {"ok": False, "error": "FACILITY_NOT_FOUND", "message": f"未找到设施: {building_ref}"}
            _, bud = found
            if bud.get("tier") != "infrastructure" or bud.get("allow_doll_will", False):
                return {
                    "ok": False,
                    "error": "NOT_INFRASTRUCTURE",
                    "building_id": bud.get("building_id"),
                    "message": f"设施「{bud.get('name')}」是个性化设施，请通过个性化运营通道使用。",
                }

            # Enforce strict anti-doll-will redline on infrastructure rules
            if act in ("modify_rules", "override_rate", "set_rate", "doll_override", "change_price"):
                if actor_c not in (COMMANDER_ACCOUNT, TREASURY_ACCOUNT):
                    return {
                        "ok": False,
                        "error": "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN",
                        "actor": actor_c,
                        "building_id": bud["building_id"],
                        "message": f"基础设施「{bud['name']}」严格由客观规则驱动，禁止人形主观意志干预规则或定价。",
                    }
                if act == "set_rate":
                    # Release lock? No, update directly inside lock
                    if bud.get("facility_type") != "bidirectional_shop":
                        return {"ok": False, "error": "NOT_A_SHOP", "message": "仅双向商店支持调整回收汇率。"}
                    rt = self._load_runtime_state(bud)
                    rates = rt.setdefault(
                        "buyback_rates",
                        {"default_rate": DEFAULT_BUYBACK_RATE, "item_rates": {}, "category_rates": {}},
                    )
                    if "default_rate" in p and p["default_rate"] is not None:
                        rates["default_rate"] = round(float(p["default_rate"]), 4)
                    if p.get("item_id") and p.get("rate") is not None:
                        rates.setdefault("item_rates", {})[str(p["item_id"])] = round(float(p["rate"]), 4)
                    if p.get("category") and p.get("rate") is not None:
                        rates.setdefault("category_rates", {})[str(p["category"])] = round(float(p["rate"]), 4)
                    self._save_runtime_state(bud["building_id"], rt)
                    return {"ok": True, "building_id": bud["building_id"], "buyback_rates": rates}
                return {"ok": False, "error": "UNSUPPORTED_RULE_ACTION", "message": f"不支持的规则操作: {act}"}

            ft = str(bud.get("facility_type") or "")
            rt = self._load_runtime_state(bud)

            if act == "shop_buy":
                if ft != "bidirectional_shop":
                    return {"ok": False, "error": "WRONG_FACILITY_TYPE", "message": f"设施「{bud['name']}」不支持 shop_buy。"}
                if not is_plugin_enabled("gfl-griffin-economy"):
                    return {"ok": False, "error": "ECONOMY_MODULE_DISABLED", "message": "经济模块未启用，无法执行商店购买。"}
                item_id = str(p.get("item_id") or "").strip()
                qty = int(p.get("quantity", 1))
                gift_to = p.get("gift_to")
                econ = self._econ()
                res = econ.shop_buy(
                    buyer=actor_c,
                    item_id=item_id,
                    quantity=qty,
                    gift_to=gift_to,
                    conversation_id=conversation_id,
                )
                if not res.get("ok"):
                    return res
                rt.setdefault("stats", {})["buy_count"] = int(rt.get("stats", {}).get("buy_count", 0)) + 1
                self._save_runtime_state(bud["building_id"], rt)
                res["building_id"] = bud["building_id"]
                res["facility_name"] = bud["name"]
                return res

            if act == "shop_sell":
                if ft != "bidirectional_shop":
                    return {"ok": False, "error": "WRONG_FACILITY_TYPE", "message": f"设施「{bud['name']}」不支持 shop_sell。"}
                if not is_plugin_enabled("gfl-griffin-economy"):
                    return {"ok": False, "error": "ECONOMY_MODULE_DISABLED", "message": "经济模块未启用，无法执行商店回收。"}
                item_path_str = str(p.get("item_path") or "").strip()
                if not item_path_str:
                    return {"ok": False, "error": "MISSING_ITEM_PATH", "message": "shop_sell 需要提供 item_path。"}
                item_p = Path(item_path_str).resolve()
                if not item_p.is_file():
                    return {"ok": False, "error": "FILE_NOT_FOUND", "message": f"物品文件不存在: {item_path_str}"}
                try:
                    obj = json.loads(item_p.read_text(encoding="utf-8"))
                except Exception as exc:
                    return {"ok": False, "error": "INVALID_OBJCT", "message": f".objct 读取失败: {exc}"}

                accept_origins = (bud.get("config") or {}).get("accept_origins")
                item_origin = obj.get("origin")
                if accept_origins and item_origin and item_origin not in accept_origins:
                    return {
                        "ok": False,
                        "error": "ORIGIN_NOT_ACCEPTED",
                        "origin": item_origin,
                        "accept_origins": accept_origins,
                        "message": f"该商店不回收来源为 {item_origin} 的物品（允许来源: {accept_origins}）。",
                    }

                quote = self._calculate_buyback(bud, rt, obj)
                econ = self._econ()
                res = econ.shop_sell(
                    seller=actor_c,
                    item_path=str(item_p),
                    payout_amount=quote["payout"],
                    memo=str(p.get("memo") or f"{bud['name']}回收：{obj.get('name', item_p.stem)}（汇率 {quote['rate']:.2f}）"),
                    conversation_id=conversation_id,
                    _bypass_chat_mode=_bypass_chat_mode,
                )
                if not res.get("ok"):
                    return res
                stats = rt.setdefault("stats", {})
                stats["sell_count"] = int(stats.get("sell_count", 0)) + 1
                stats["total_payout"] = int(stats.get("total_payout", 0)) + int(quote["payout"])
                self._save_runtime_state(bud["building_id"], rt)
                res["building_id"] = bud["building_id"]
                res["facility_name"] = bud["name"]
                res["buyback_quote"] = quote
                return res

            if act == "produce":
                if ft != "factory":
                    return {"ok": False, "error": "WRONG_FACILITY_TYPE", "message": f"设施「{bud['name']}」不是工厂，不支持 produce。"}
                return self._execute_factory_produce_unlocked(
                    actor_c=actor_c,
                    bud=bud,
                    rt=rt,
                    params=p,
                    conversation_id=conversation_id,
                    _bypass_chat_mode=_bypass_chat_mode,
                )

            return {"ok": False, "error": "UNSUPPORTED_ACTION", "message": f"基础设施不支持的操作: {act}"}

    def _execute_factory_produce_unlocked(
        self,
        *,
        actor_c: str,
        bud: Dict[str, Any],
        rt: Dict[str, Any],
        params: Dict[str, Any],
        conversation_id: Optional[str],
        _bypass_chat_mode: bool,
    ) -> Dict[str, Any]:
        recipe_id = str(params.get("recipe_id") or "").strip()
        recipes = (bud.get("config") or {}).get("recipes") or []
        recipe = None
        for r in recipes:
            if r.get("recipe_id") == recipe_id or r.get("name") == recipe_id:
                recipe = r
                break
        if recipe is None:
            return {
                "ok": False,
                "error": "RECIPE_NOT_FOUND",
                "recipe_id": recipe_id,
                "available_recipes": [r.get("recipe_id") for r in recipes],
                "message": f"工厂「{bud['name']}」未找到配方: {recipe_id}",
            }

        rid = str(recipe["recipe_id"])
        today = _today_str()
        daily_counts = rt.setdefault("daily_counts", {})
        today_map = daily_counts.setdefault(today, {})
        used_today = int(today_map.get(rid, 0))
        daily_limit = int(recipe.get("daily_limit", 5))
        if used_today >= daily_limit:
            return {
                "ok": False,
                "error": "DAILY_LIMIT_REACHED",
                "recipe_id": rid,
                "used_today": used_today,
                "daily_limit": daily_limit,
                "message": f"配方「{recipe.get('name', rid)}」今日产能已达上限（{used_today}/{daily_limit}）。",
            }

        cooldown_sec = int(recipe.get("cooldown_sec", 0))
        last_used_map = rt.setdefault("last_used_ts", {})
        last_ts = float(last_used_map.get(rid, 0.0))
        now_ts = time.time()
        if cooldown_sec > 0 and last_ts > 0 and (now_ts - last_ts) < cooldown_sec:
            remain = int(cooldown_sec - (now_ts - last_ts)) + 1
            return {
                "ok": False,
                "error": "COOLDOWN_ACTIVE",
                "recipe_id": rid,
                "retry_after_sec": remain,
                "message": f"配方「{recipe.get('name', rid)}」生产线冷却中，还需等待约 {remain} 秒。",
            }

        # Validate input .objct materials if required by recipe
        req_inputs = recipe.get("inputs") or []
        input_paths_raw = params.get("input_paths") or []
        consumed_paths: List[Tuple[Path, Optional[str]]] = []
        if req_inputs:
            if len(input_paths_raw) < sum(int(req.get("count", 1)) for req in req_inputs):
                return {
                    "ok": False,
                    "error": "INSUFFICIENT_INPUT_MATERIALS",
                    "required_inputs": req_inputs,
                    "message": "提供的原材料 .objct 数量不足。",
                }
            pool: List[Tuple[Path, Dict[str, Any]]] = []
            for raw_p in input_paths_raw:
                ip = Path(str(raw_p)).resolve()
                ver = self.mgr.reg.verify_objct_file(ip)
                if not ver.get("ok"):
                    return {
                        "ok": False,
                        "error": ver.get("error", "INVALID_INPUT_OBJCT"),
                        "item_path": str(ip),
                        "message": f"原材料校验失败: {ver.get('message')}",
                    }
                obj = ver["obj"]
                owner_raw = obj.get("owner")
                if owner_raw and resolve_account_name(str(owner_raw)) != actor_c:
                    return {
                        "ok": False,
                        "error": "NOT_MATERIAL_OWNER",
                        "item_path": str(ip),
                        "message": f"原材料 {ip.name} 不属于 {actor_c}。",
                    }
                pool.append((ip, obj))

            used_indices: set[int] = set()
            for req in req_inputs:
                need = int(req.get("count", 1))
                req_tag = req.get("tag")
                req_name = req.get("name")
                matched = 0
                for idx_i, (ip, obj) in enumerate(pool):
                    if idx_i in used_indices:
                        continue
                    tags = obj.get("tags") or []
                    ok_match = True
                    if req_tag and req_tag not in tags:
                        ok_match = False
                    if req_name and req_name not in str(obj.get("name", "")):
                        ok_match = False
                    if ok_match:
                        used_indices.add(idx_i)
                        consumed_paths.append((ip, obj.get("asset_id")))
                        matched += 1
                        if matched >= need:
                            break
                if matched < need:
                    return {
                        "ok": False,
                        "error": "MATERIAL_MISMATCH",
                        "required_input": req,
                        "message": f"未匹配到足够的原材料（需要 {req}）。",
                    }

        # Charge processing fee if configured and economy enabled
        fee_mny = int(recipe.get("fee_mny", 0))
        tx_res = None
        if fee_mny > 0 and is_plugin_enabled("gfl-griffin-economy"):
            econ = self._econ()
            tx_res = econ.transfer(
                sender=actor_c,
                recipient=TREASURY_ACCOUNT,
                amount=fee_mny,
                memo=f"{bud['name']}加工费：{recipe.get('name', rid)}",
                conversation_id=conversation_id,
                _bypass_chat_mode=_bypass_chat_mode,
                _tx_type="factory_fee",
            )
            if not tx_res.get("ok"):
                return tx_res

        # Consume input .objct items
        for ip, aid in consumed_paths:
            if ip.is_file():
                ip.unlink()
            self.mgr.reg.maybe_remove_objct(ip, asset_id=aid, event="FACTORY_CONSUME")

        # Mint output .objct item
        out_spec = recipe.get("output_item") or {}
        out_name = _safe_filename(str(out_spec.get("name") or recipe.get("name") or rid))
        if actor_c == COMMANDER_ACCOUNT:
            dest_dir = self.mgr.root / "指挥官办公室" / "locker" / "礼物盒"
        else:
            info = self.mgr.ensure_home(actor_c)
            dest_dir = Path(info["home_path"]) / "locker" / "礼物盒"
        dest_dir.mkdir(parents=True, exist_ok=True)
        self.mgr.reg.maybe_seal_dir(dest_dir, owner=actor_c)

        out_path = dest_dir / f"{out_name}{ITEM_EXT}"
        if out_path.exists():
            out_path = dest_dir / f"{out_name}_{secrets.token_hex(4)}{ITEM_EXT}"

        item_payload = {
            "name": out_name,
            "item_id": out_spec.get("item_id", f"factory_{rid}"),
            "category": out_spec.get("category", "crafted"),
            "description": out_spec.get("description", f"由{bud['name']}按配方 {rid} 自动化生产。"),
            "owner": actor_c,
            "from": bud["name"],
            "building_id": bud["building_id"],
            "recipe_id": rid,
            "unit_price": int(out_spec.get("estimated_value", max(fee_mny, 20))),
            "quantity": int(out_spec.get("quantity", 1)),
            "tags": list(out_spec.get("tags", [])) + ["工厂产出"],
            "created_at": now_iso(),
            "note": out_spec.get("note", f"产自基础设施「{bud['name']}」。"),
        }
        serialized = json.dumps(item_payload, ensure_ascii=False, indent=2) + "\n"
        ok_w, quota_or_err = self.mgr._guard_write(len(serialized.encode("utf-8")) + 512)
        if not ok_w:
            return quota_or_err

        _atomic_write_text(out_path, serialized)
        seal_res = self.mgr.reg.maybe_seal_objct(
            out_path,
            owner=actor_c,
            origin="FACTORY",
            event="FACTORY_PRODUCE",
            holder=actor_c,
        )

        today_map[rid] = used_today + 1
        last_used_map[rid] = now_ts
        stats = rt.setdefault("stats", {})
        stats["produce_count"] = int(stats.get("produce_count", 0)) + 1
        self._save_runtime_state(bud["building_id"], rt)

        return {
            "ok": True,
            "building_id": bud["building_id"],
            "facility_name": bud["name"],
            "actor": actor_c,
            "recipe_id": rid,
            "fee_mny": fee_mny,
            "tx_id": tx_res["tx_id"] if tx_res else None,
            "consumed_count": len(consumed_paths),
            "output_item_path": str(out_path),
            "output_item_name": out_name,
            "asset_id": seal_res.get("asset_id") if isinstance(seal_res, dict) else None,
            "used_today": today_map[rid],
            "daily_limit": daily_limit,
            "quota": quota_or_err,
        }

    # ---------------- Personalized Facility Service Commit ----------------

    def commit_personalized_service(
        self,
        actor: str,
        building_ref: str,
        operator_decision: Dict[str, Any],
        conversation_id: Optional[str] = None,
        _bypass_chat_mode: bool = False,
    ) -> Dict[str, Any]:
        """Atomically commit a doll operator's service decision for a personalized facility."""
        if not _bypass_chat_mode and conversation_id is not None:
            blocked = self.mgr._require_chat_mode(conversation_id, "facility_operate")
            if blocked:
                return blocked

        actor_c = resolve_account_name(actor)
        dec = dict(operator_decision or {})

        with self._locked():
            found = self._find_bud_unlocked(building_ref)
            if not found:
                return {"ok": False, "error": "FACILITY_NOT_FOUND", "message": f"未找到设施: {building_ref}"}
            _, bud = found
            if bud.get("tier") != "personalized" or not bud.get("allow_doll_will", False):
                return {
                    "ok": False,
                    "error": "INFRASTRUCTURE_DOLL_WILL_FORBIDDEN",
                    "building_id": bud.get("building_id"),
                    "message": f"设施「{bud.get('name')}」是基础设施，不允许通过人形意志运营通道提交。",
                }

            operator_c = resolve_character_name(str(bud.get("operator") or bud.get("owner")))
            accepted = bool(dec.get("accepted", True))
            narrative = str(dec.get("narrative") or "").strip()
            operator_note = str(dec.get("operator_note") or "").strip()
            rt = self._load_runtime_state(bud)

            if not accepted:
                rt.setdefault("service_log", []).append(
                    {
                        "ts": now_iso(),
                        "visitor": actor_c,
                        "operator": operator_c,
                        "accepted": False,
                        "reason": str(dec.get("reason") or operator_note or "店主暂不接待"),
                    }
                )
                self._save_runtime_state(bud["building_id"], rt)
                return {
                    "ok": True,
                    "accepted": False,
                    "building_id": bud["building_id"],
                    "facility_name": bud["name"],
                    "operator": operator_c,
                    "visitor": actor_c,
                    "reason": str(dec.get("reason") or operator_note or "店主暂不接待"),
                    "narrative": narrative,
                }

            # Resolve item from catalog or custom_item
            catalog = (bud.get("config") or {}).get("catalog") or []
            chosen_spec: Optional[Dict[str, Any]] = None
            req_item_id = str(dec.get("item_id") or "").strip()
            if req_item_id:
                for c_item in catalog:
                    if c_item.get("item_id") == req_item_id or c_item.get("name") == req_item_id:
                        chosen_spec = dict(c_item)
                        break

            custom_item = dec.get("custom_item")
            if isinstance(custom_item, dict) and custom_item.get("name"):
                base = dict(chosen_spec or {})
                base.update(custom_item)
                chosen_spec = base

            if chosen_spec is None:
                return {
                    "ok": False,
                    "error": "MISSING_SERVICE_ITEM",
                    "message": "个性化设施成交决策必须指定有效的 item_id 或 custom_item。",
                }

            price_mny = int(dec["price_mny"]) if "price_mny" in dec and dec["price_mny"] is not None else int(chosen_spec.get("price", 0))
            if price_mny < 0:
                return {"ok": False, "error": "INVALID_PRICE", "message": "成交价格不能为负数。"}

            tx_res = None
            if price_mny > 0 and actor_c != operator_c and is_plugin_enabled("gfl-griffin-economy"):
                econ = self._econ()
                tx_res = econ.transfer(
                    sender=actor_c,
                    recipient=operator_c,
                    amount=price_mny,
                    memo=f"{bud['name']}消费：{chosen_spec['name']}（店主：{operator_c}）",
                    conversation_id=conversation_id,
                    _bypass_chat_mode=_bypass_chat_mode,
                    _tx_type="facility_service",
                )
                if not tx_res.get("ok"):
                    return tx_res

            # Deliver personalized .objct
            item_name = _safe_filename(str(chosen_spec["name"]))
            if actor_c == COMMANDER_ACCOUNT:
                dest_dir = self.mgr.root / "指挥官办公室" / "locker" / "礼物盒"
            else:
                info = self.mgr.ensure_home(actor_c)
                dest_dir = Path(info["home_path"]) / "locker" / "礼物盒"
            dest_dir.mkdir(parents=True, exist_ok=True)
            self.mgr.reg.maybe_seal_dir(dest_dir, owner=actor_c)

            item_path = dest_dir / f"{item_name}{ITEM_EXT}"
            if item_path.exists():
                item_path = dest_dir / f"{item_name}_{secrets.token_hex(4)}{ITEM_EXT}"

            item_payload = {
                "name": item_name,
                "item_id": chosen_spec.get("item_id", f"pers_{secrets.token_hex(4)}"),
                "category": chosen_spec.get("category", "specialty"),
                "description": chosen_spec.get("description", f"购自 {bud['name']}。"),
                "owner": actor_c,
                "from": operator_c,
                "building_id": bud["building_id"],
                "facility_name": bud["name"],
                "operator": operator_c,
                "unit_price": price_mny if price_mny > 0 else int(chosen_spec.get("price", 20)),
                "paid_mny": price_mny,
                "quantity": int(dec.get("quantity", 1)),
                "tags": list(chosen_spec.get("tags", [])) + [bud["name"], f"店主:{operator_c}"],
                "operator_note": operator_note or chosen_spec.get("note", ""),
                "created_at": now_iso(),
            }
            serialized = json.dumps(item_payload, ensure_ascii=False, indent=2) + "\n"
            ok_w, quota_or_err = self.mgr._guard_write(len(serialized.encode("utf-8")) + 512)
            if not ok_w:
                return quota_or_err

            _atomic_write_text(item_path, serialized)
            seal_res = self.mgr.reg.maybe_seal_objct(
                item_path,
                owner=actor_c,
                origin="PERSONALIZED_FACILITY",
                event="FACILITY_SERVICE",
                holder=actor_c,
            )

            rt.setdefault("service_log", []).append(
                {
                    "ts": now_iso(),
                    "visitor": actor_c,
                    "operator": operator_c,
                    "accepted": True,
                    "item_name": item_name,
                    "price_mny": price_mny,
                    "tx_id": tx_res["tx_id"] if tx_res else None,
                    "operator_note": operator_note,
                }
            )
            stats = rt.setdefault("stats", {})
            stats["service_count"] = int(stats.get("service_count", 0)) + 1
            stats["revenue_mny"] = int(stats.get("revenue_mny", 0)) + price_mny
            self._save_runtime_state(bud["building_id"], rt)

            return {
                "ok": True,
                "accepted": True,
                "building_id": bud["building_id"],
                "facility_name": bud["name"],
                "operator": operator_c,
                "visitor": actor_c,
                "item_name": item_name,
                "item_path": str(item_path),
                "asset_id": seal_res.get("asset_id") if isinstance(seal_res, dict) else None,
                "price_mny": price_mny,
                "currency": CURRENCY_NAME,
                "tx_id": tx_res["tx_id"] if tx_res else None,
                "operator_note": operator_note,
                "narrative": narrative,
                "quota": quota_or_err,
            }
