#!/usr/bin/env python3
"""Griffin Local Asset Uniqueness & Cryptographic Registry Manager.

Provides Ed25519-signed uniqueness for:
1. Space deeds (`.deed` files inside every legal directory).
2. `.objct` items (unique `asset_id`, `serial`, `origin`, `provenance`, `sig`).
3. Non-invasive dual-signed documents (memories, diaries, transcripts, rules, logs).

Lock ordering invariant (strictly maintained):
  .fact.lock / .gchat.lock -> .ledger.lock -> .registry.lock
RegistryManager ONLY ever acquires `.registry.lock` (innermost lock).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

import ed25519_pure as ed25519  # noqa: E402
from capability import is_plugin_enabled  # noqa: E402

TZ_SHANGHAI = timezone(timedelta(hours=8))
DEFAULT_GRIFFIN_ROOT = Path(
    os.environ.get("GFL_GRIFFIN_ROOT") or (Path.home() / "griffin_workspace" / "griffin")
)
DEED_FILENAME = ".deed"
ITEM_EXT = ".objct"
BUD_EXT = ".bud"
MNY_EXT = ".mny"


def now_iso() -> str:
    return datetime.now(TZ_SHANGHAI).isoformat(timespec="seconds")


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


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


def infer_space_meta(rel_path: str) -> Tuple[str, str]:
    """Infer (owner, tier) from a Griffin-relative directory path."""
    parts = [p for p in rel_path.split("/") if p and p != "."]
    if not parts:
        return "格里芬后勤", "L1"
    top = parts[0]
    if top == "格里芬公共区":
        return "格里芬后勤", "L1"
    if top == "指挥官办公室":
        return "指挥官", "L3"
    owner = top[:-2] if top.endswith("的家") else top
    if len(parts) == 1:
        return owner, "L1"
    sub = parts[1]
    if sub in ("private", "memory", "relations", "wallet"):
        return owner, "L3"
    if sub == "locker":
        return owner, "L2"
    return owner, "L1"


def default_doc_immutable(rel_path: str, griffin_root: Optional[Path] = None) -> bool:
    """Return True if a document path represents an archived/immutable asset."""
    norm = rel_path.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    fname = parts[-1] if parts else ""

    # Archived session memories are immutable once sealed
    if len(parts) >= 4 and parts[-3] == "memory" and parts[-2] == "sessions" and fname.endswith(".md"):
        return True

    # Closed Gchat / Fact transcripts are immutable; active ones are mutable
    if (fname.startswith("Gchat") or fname.startswith("Fact")) and fname.endswith(".md"):
        if griffin_root is not None:
            fp = griffin_root / norm
            if fp.is_file():
                try:
                    txt = fp.read_text(encoding="utf-8", errors="replace")
                    if "## 散场记录" in txt or "## 活动结束" in txt:
                        return True
                except OSError:
                    pass
        return False

    return False


def is_meta_rel(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    return norm == "_meta" or norm.startswith("_meta/")


class RegistryManager:
    """Manages local uniqueness registry, `.deed` space deeds, `.objct` seals, and doc hashes."""

    def __init__(self, griffin_root: Optional[Path] = None) -> None:
        self.root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
        self.meta_dir = self.root / "_meta"
        self.keys_dir = self.meta_dir / "keys"
        self.priv_key_path = self.keys_dir / "registry_ed25519.key"
        self.registry_dir = self.meta_dir / "registry"
        self.pub_key_path = self.registry_dir / "public_key.json"
        self.chain_path = self.registry_dir / "registry.jsonl"
        self.index_path = self.registry_dir / "active_index.json"
        self.genesis_manifest_path = self.registry_dir / "genesis_manifest.json"
        self.lock_path = self.registry_dir / ".registry.lock"
        self.audit_path = self.meta_dir / "watchdog_audit.jsonl"
        self.quarantine_dir = self.meta_dir / "quarantine"

    @classmethod
    def is_enabled_for(cls, griffin_root: Path) -> bool:
        root = Path(griffin_root).resolve()
        if (root / "_meta/registry/active_index.json").is_file():
            return True
        return is_plugin_enabled("gfl-griffin-integrity")

    @contextmanager
    def locked(self):
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _rel(self, path: Path) -> str:
        resolved = Path(path).resolve()
        try:
            rel = resolved.relative_to(self.root).as_posix()
        except ValueError as exc:
            raise ValueError(f"路径不在格里芬根目录内: {path}") from exc
        return "." if rel == "." else rel

    def _ensure_keys_unlocked(self) -> Tuple[str, str]:
        self.keys_dir.mkdir(parents=True, exist_ok=True)
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.keys_dir, 0o700)
        except OSError:
            pass

        if self.priv_key_path.is_file():
            data = json.loads(self.priv_key_path.read_text(encoding="utf-8"))
            seed_hex = data["seed_hex"]
            pub_hex = data["public_key_hex"]
        else:
            seed_hex, pub_hex = ed25519.generate_keypair_hex()
            _atomic_write_text(
                self.priv_key_path,
                json.dumps(
                    {
                        "version": "1.0",
                        "algorithm": "Ed25519-RFC8032",
                        "purpose": "griffin_asset_registry",
                        "created_at": now_iso(),
                        "seed_hex": seed_hex,
                        "public_key_hex": pub_hex,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                mode=0o600,
            )

        if not self.pub_key_path.is_file():
            _atomic_write_text(
                self.pub_key_path,
                json.dumps(
                    {
                        "version": "1.0",
                        "algorithm": "Ed25519-RFC8032",
                        "purpose": "griffin_asset_registry",
                        "public_key_hex": pub_hex,
                        "updated_at": now_iso(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
            )
        return seed_hex, pub_hex

    def get_public_key_hex(self) -> Optional[str]:
        if self.pub_key_path.is_file():
            try:
                return json.loads(self.pub_key_path.read_text(encoding="utf-8")).get("public_key_hex")
            except Exception:
                return None
        return None

    def _load_index_unlocked(self, pub_hex: str) -> Dict[str, Any]:
        if self.index_path.is_file():
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            data.setdefault("dirs", {})
            data.setdefault("objects", {})
            data.setdefault("buildings", {})
            data.setdefault("docs", {})
            counters = data.setdefault("counters", {"obj": 0, "doc": 0, "dir": 0, "bud": 0})
            counters.setdefault("obj", 0)
            counters.setdefault("doc", 0)
            counters.setdefault("dir", 0)
            counters.setdefault("bud", 0)
            if not data.get("public_key_hex"):
                data["public_key_hex"] = pub_hex
            return data
        return {
            "version": "1.0",
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "public_key_hex": pub_hex,
            "counters": {"obj": 0, "doc": 0, "dir": 0, "bud": 0},
            "dirs": {},
            "objects": {},
            "buildings": {},
            "docs": {},
        }

    def _save_index_unlocked(self, idx: Dict[str, Any]) -> None:
        idx["updated_at"] = now_iso()
        _atomic_write_text(
            self.index_path,
            json.dumps(idx, ensure_ascii=False, indent=2) + "\n",
        )

    def _last_chain_meta_unlocked(self) -> Tuple[int, str]:
        if not self.chain_path.is_file():
            return 0, "0" * 64
        last_line = ""
        with self.chain_path.open("r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s:
                    last_line = s
        if not last_line:
            return 0, "0" * 64
        rec = json.loads(last_line)
        return int(rec.get("seq", 0)), str(rec.get("record_hash", "0" * 64))

    def _append_chain_unlocked(self, seed_hex: str, event: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        prev_seq, prev_hash = self._last_chain_meta_unlocked()
        body = {
            "seq": prev_seq + 1,
            "ts": now_iso(),
            "prev_hash": prev_hash,
            "event": event,
            "payload": payload,
        }
        rec_hash = _sha256_bytes(_canonical_bytes(body))
        sig = ed25519.sign_hex(seed_hex, rec_hash.encode("ascii"))
        rec = dict(body)
        rec["record_hash"] = rec_hash
        rec["sig"] = sig
        self.registry_dir.mkdir(parents=True, exist_ok=True)
        with self.chain_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        return rec

    # ---------------- Signing Helpers ----------------

    @staticmethod
    def _deed_sign_payload(deed: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in deed.items() if k != "sig"}

    @staticmethod
    def _objct_sign_payload(obj: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in obj.items() if k != "sig"}

    @staticmethod
    def _bud_sign_payload(bud: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in bud.items() if k != "sig"}

    @staticmethod
    def _doc_sign_payload(entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "doc_id": entry["doc_id"],
            "rel_path": entry["rel_path"],
            "content_sha256": entry["content_sha256"],
            "immutable": bool(entry["immutable"]),
            "version": int(entry["version"]),
            "origin": entry.get("origin", "MCP"),
        }

    # ---------------- Directory (.deed) Sealing ----------------

    def _seal_dir_unlocked(
        self,
        seed_hex: str,
        pub_hex: str,
        idx: Dict[str, Any],
        dir_path: Path,
        *,
        owner: Optional[str] = None,
        tier: Optional[str] = None,
        origin: str = "MCP",
        force: bool = False,
    ) -> Dict[str, Any]:
        resolved = Path(dir_path).resolve()
        rel = self._rel(resolved)
        if rel == "." or is_meta_rel(rel):
            return {"skipped": True, "rel_path": rel}

        # Seal parent directories first
        if resolved.parent != self.root and resolved.parent != resolved:
            p_rel = self._rel(resolved.parent)
            if p_rel != "." and not is_meta_rel(p_rel) and p_rel not in idx["dirs"]:
                self._seal_dir_unlocked(seed_hex, pub_hex, idx, resolved.parent, origin=origin)

        resolved.mkdir(parents=True, exist_ok=True)
        deed_path = resolved / DEED_FILENAME

        existing_idx = idx["dirs"].get(rel)
        if not force and existing_idx and deed_path.is_file():
            try:
                cur_deed = json.loads(deed_path.read_text(encoding="utf-8"))
                if (
                    cur_deed.get("space_id") == existing_idx.get("space_id")
                    and cur_deed.get("rel_path") == rel
                    and ed25519.verify_hex(
                        pub_hex,
                        _canonical_bytes(self._deed_sign_payload(cur_deed)),
                        str(cur_deed.get("sig", "")),
                    )
                ):
                    return existing_idx
            except Exception:
                pass

        inf_owner, inf_tier = infer_space_meta(rel)
        final_owner = owner or (existing_idx.get("owner") if existing_idx else inf_owner)
        final_tier = tier or (existing_idx.get("tier") if existing_idx else inf_tier)

        if existing_idx and existing_idx.get("space_id"):
            space_id = existing_idx["space_id"]
            created_at = existing_idx.get("created_at") or now_iso()
            final_origin = existing_idx.get("origin") or origin
        else:
            idx["counters"]["dir"] = int(idx["counters"].get("dir", 0)) + 1
            slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", rel).strip("_")[:24] or "space"
            space_id = f"spc_{slug}_{secrets.token_hex(4)}"
            created_at = now_iso()
            final_origin = origin

        deed: Dict[str, Any] = {
            "version": "1.0",
            "space_id": space_id,
            "rel_path": rel,
            "owner": final_owner,
            "tier": final_tier,
            "origin": final_origin,
            "created_at": created_at,
        }
        deed["sig"] = ed25519.sign_hex(seed_hex, _canonical_bytes(self._deed_sign_payload(deed)))
        _atomic_write_text(deed_path, json.dumps(deed, ensure_ascii=False, indent=2) + "\n")

        idx["dirs"][rel] = deed
        self._append_chain_unlocked(
            seed_hex,
            "SEAL_DIR",
            {"space_id": space_id, "rel_path": rel, "owner": final_owner, "tier": final_tier, "origin": final_origin},
        )
        return deed

    def seal_dir(
        self,
        dir_path: Path,
        *,
        owner: Optional[str] = None,
        tier: Optional[str] = None,
        origin: str = "MCP",
        force: bool = False,
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            res = self._seal_dir_unlocked(
                seed_hex, pub_hex, idx, Path(dir_path), owner=owner, tier=tier, origin=origin, force=force
            )
            self._save_index_unlocked(idx)
            return res

    # ---------------- .objct Item Sealing ----------------

    def _seal_objct_unlocked(
        self,
        seed_hex: str,
        pub_hex: str,
        idx: Dict[str, Any],
        file_path: Path,
        *,
        owner: Optional[str] = None,
        origin: str = "MCP",
        event: str = "SEAL",
        holder: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        resolved = Path(file_path).resolve()
        rel = self._rel(resolved)
        if is_meta_rel(rel):
            return {"skipped": True, "rel_path": rel}
        if not resolved.is_file():
            raise FileNotFoundError(f"物品文件不存在: {resolved}")

        # Ensure parent directory is sealed
        p_rel = self._rel(resolved.parent)
        if p_rel != "." and not is_meta_rel(p_rel) and p_rel not in idx["dirs"]:
            self._seal_dir_unlocked(seed_hex, pub_hex, idx, resolved.parent, origin=origin)

        raw_text = resolved.read_text(encoding="utf-8", errors="replace").strip()
        if not raw_text:
            obj = {
                "name": resolved.stem,
                "category": "legacy_item",
                "description": "",
                "quantity": 1,
                "tags": ["存量追认"],
                "legacy_empty": True,
            }
        else:
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    obj = parsed
                else:
                    obj = {
                        "name": resolved.stem,
                        "category": "legacy_item",
                        "raw_payload": parsed,
                        "quantity": 1,
                        "tags": ["存量追认"],
                    }
            except json.JSONDecodeError:
                obj = {
                    "name": resolved.stem,
                    "category": "legacy_item",
                    "description": raw_text[:200],
                    "raw_text": raw_text,
                    "quantity": 1,
                    "tags": ["存量追认"],
                }

        existing_id = obj.get("asset_id")
        if not force and existing_id and existing_id in idx["objects"]:
            reg_entry = idx["objects"][existing_id]
            if reg_entry.get("rel_path") == rel and ed25519.verify_hex(
                pub_hex,
                _canonical_bytes(self._objct_sign_payload(obj)),
                str(obj.get("sig", "")),
            ):
                cur_sha = _sha256_file(resolved)
                if cur_sha == reg_entry.get("content_sha256"):
                    return reg_entry

        inf_owner, _ = infer_space_meta(p_rel)
        final_owner = owner or obj.get("owner") or inf_owner
        obj["owner"] = final_owner

        if existing_id and existing_id in idx["objects"] and idx["objects"][existing_id].get("rel_path") == rel:
            asset_id = existing_id
            serial = obj.get("serial") or idx["objects"][existing_id].get("serial")
            final_origin = obj.get("origin") or origin
        else:
            idx["counters"]["obj"] = int(idx["counters"].get("obj", 0)) + 1
            date_tag = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
            asset_id = f"obj_{date_tag}_{secrets.token_hex(6)}"
            serial = f"{origin}-{idx['counters']['obj']:04d}"
            final_origin = origin

        obj["asset_id"] = asset_id
        obj["serial"] = serial
        obj["origin"] = final_origin
        prov = obj.get("provenance")
        if not isinstance(prov, list):
            prov = []
        prov.append(
            {
                "ts": now_iso(),
                "event": event,
                "holder": holder or final_owner,
                "rel_path": rel,
            }
        )
        obj["provenance"] = prov
        obj.pop("sig", None)
        obj["sig"] = ed25519.sign_hex(seed_hex, _canonical_bytes(self._objct_sign_payload(obj)))

        serialized = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(resolved, serialized)
        sha = _sha256_bytes(serialized.encode("utf-8"))

        entry = {
            "asset_id": asset_id,
            "serial": serial,
            "rel_path": rel,
            "owner": final_owner,
            "origin": final_origin,
            "content_sha256": sha,
            "sig": obj["sig"],
            "updated_at": now_iso(),
        }
        idx["objects"][asset_id] = entry
        self._append_chain_unlocked(
            seed_hex,
            "SEAL_OBJCT",
            {
                "asset_id": asset_id,
                "serial": serial,
                "rel_path": rel,
                "owner": final_owner,
                "origin": final_origin,
                "event": event,
                "content_sha256": sha,
            },
        )
        return entry

    def seal_objct(
        self,
        file_path: Path,
        *,
        owner: Optional[str] = None,
        origin: str = "MCP",
        event: str = "SEAL",
        holder: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            res = self._seal_objct_unlocked(
                seed_hex,
                pub_hex,
                idx,
                Path(file_path),
                owner=owner,
                origin=origin,
                event=event,
                holder=holder,
                force=force,
            )
            self._save_index_unlocked(idx)
            return res

    def move_objct(
        self,
        old_path: Path,
        new_path: Path,
        *,
        new_owner: Optional[str] = None,
        event: str = "MOVE",
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            old_rel = self._rel(Path(old_path))
            new_resolved = Path(new_path).resolve()
            new_rel = self._rel(new_resolved)

            p_rel = self._rel(new_resolved.parent)
            if p_rel != "." and not is_meta_rel(p_rel) and p_rel not in idx["dirs"]:
                self._seal_dir_unlocked(seed_hex, pub_hex, idx, new_resolved.parent, origin="MCP")

            obj = json.loads(new_resolved.read_text(encoding="utf-8"))
            asset_id = obj.get("asset_id")
            if not asset_id:
                # Fallback lookup by old_rel
                for aid, ent in idx["objects"].items():
                    if ent.get("rel_path") == old_rel:
                        asset_id = aid
                        break

            if asset_id and asset_id in idx["objects"]:
                if new_owner:
                    obj["owner"] = new_owner
                prov = obj.get("provenance")
                if not isinstance(prov, list):
                    prov = []
                prov.append(
                    {
                        "ts": now_iso(),
                        "event": event,
                        "holder": obj.get("owner"),
                        "from_path": old_rel,
                        "rel_path": new_rel,
                    }
                )
                obj["provenance"] = prov
                obj.pop("sig", None)
                obj["sig"] = ed25519.sign_hex(seed_hex, _canonical_bytes(self._objct_sign_payload(obj)))
                serialized = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
                _atomic_write_text(new_resolved, serialized)
                sha = _sha256_bytes(serialized.encode("utf-8"))
                entry = dict(idx["objects"][asset_id])
                entry["rel_path"] = new_rel
                entry["owner"] = obj.get("owner")
                entry["content_sha256"] = sha
                entry["sig"] = obj["sig"]
                entry["updated_at"] = now_iso()
                idx["objects"][asset_id] = entry
                self._append_chain_unlocked(
                    seed_hex,
                    "MOVE_OBJCT",
                    {
                        "asset_id": asset_id,
                        "from_path": old_rel,
                        "to_path": new_rel,
                        "owner": obj.get("owner"),
                        "content_sha256": sha,
                    },
                )
            else:
                entry = self._seal_objct_unlocked(
                    seed_hex, pub_hex, idx, new_resolved, owner=new_owner, origin="MCP", event=event
                )
            self._save_index_unlocked(idx)
            return entry

    def remove_objct(self, file_path: Path, *, asset_id: Optional[str] = None, event: str = "TAKE") -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            rel = self._rel(Path(file_path))
            target_id = asset_id
            if not target_id:
                for aid, ent in list(idx["objects"].items()):
                    if ent.get("rel_path") == rel:
                        target_id = aid
                        break
            if target_id and target_id in idx["objects"]:
                removed = idx["objects"].pop(target_id)
                self._append_chain_unlocked(
                    seed_hex,
                    "REMOVE_OBJCT",
                    {"asset_id": target_id, "rel_path": rel, "event": event},
                )
                self._save_index_unlocked(idx)
                return {"removed": True, "asset_id": target_id, "entry": removed}
            return {"removed": False, "rel_path": rel}

    def verify_objct_file(self, file_path: Path) -> Dict[str, Any]:
        """Verify that an .objct file is valid JSON and passes registry uniqueness & Ed25519 checks."""
        resolved = Path(file_path).resolve()
        if not resolved.is_file():
            return {"ok": False, "error": "FILE_NOT_FOUND", "message": f"物品文件不存在: {resolved}"}
        try:
            obj = json.loads(resolved.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": "INVALID_JSON", "message": f".objct JSON 解析失败: {exc}"}
        if not isinstance(obj, dict):
            return {"ok": False, "error": "INVALID_OBJCT", "message": ".objct 内容必须为 JSON 对象"}

        if not self.is_enabled_for(self.root) or not self.index_path.is_file():
            return {"ok": True, "registry_checked": False, "obj": obj}

        with self.locked():
            pub_hex = self.get_public_key_hex()
            if not pub_hex:
                return {"ok": False, "error": "REGISTRY_NO_PUBKEY", "message": "注册表公钥缺失"}
            idx = self._load_index_unlocked(pub_hex)
            rel = self._rel(resolved)
            aid = obj.get("asset_id")
            if not aid or aid not in idx["objects"]:
                return {
                    "ok": False,
                    "error": "UNREGISTERED_OBJCT",
                    "rel_path": rel,
                    "message": "该 .objct 未在唯一性注册表登记，拒绝交易。",
                }
            reg_obj = idx["objects"][aid]
            if reg_obj.get("rel_path") != rel:
                return {
                    "ok": False,
                    "error": "CLONE_DETECTED",
                    "asset_id": aid,
                    "rel_path": rel,
                    "original_rel_path": reg_obj.get("rel_path"),
                    "message": f"检测到 .objct 克隆体（asset_id={aid}），拒绝交易。",
                }
            sig_ok = ed25519.verify_hex(
                pub_hex,
                _canonical_bytes(self._objct_sign_payload(obj)),
                str(obj.get("sig", "")),
            )
            sha_ok = _sha256_file(resolved) == reg_obj.get("content_sha256")
            if not sig_ok or not sha_ok:
                return {
                    "ok": False,
                    "error": "TAMPERED_OBJCT",
                    "asset_id": aid,
                    "rel_path": rel,
                    "message": "该 .objct 签名或内容哈希校验失败，拒绝交易。",
                }
            return {"ok": True, "registry_checked": True, "asset_id": aid, "obj": obj, "entry": reg_obj}

    # ---------------- .bud Facility Sealing ----------------

    def _seal_bud_unlocked(
        self,
        seed_hex: str,
        pub_hex: str,
        idx: Dict[str, Any],
        file_path: Path,
        *,
        owner: Optional[str] = None,
        origin: str = "COMMANDER_BUILD",
        event: str = "BUILD",
        actor: str = "指挥官",
        force: bool = False,
    ) -> Dict[str, Any]:
        resolved = Path(file_path).resolve()
        rel = self._rel(resolved)
        if is_meta_rel(rel):
            return {"skipped": True, "rel_path": rel}
        if not resolved.is_file():
            raise FileNotFoundError(f"设施蓝图文件不存在: {resolved}")

        p_rel = self._rel(resolved.parent)
        if p_rel != "." and not is_meta_rel(p_rel) and p_rel not in idx["dirs"]:
            self._seal_dir_unlocked(seed_hex, pub_hex, idx, resolved.parent, origin=origin)

        raw_text = resolved.read_text(encoding="utf-8", errors="replace").strip()
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError(f"设施蓝图内容必须为 JSON 对象: {resolved}")
        bud = parsed

        existing_id = bud.get("building_id")
        if not force and existing_id and existing_id in idx["buildings"]:
            reg_entry = idx["buildings"][existing_id]
            if reg_entry.get("rel_path") == rel and ed25519.verify_hex(
                pub_hex,
                _canonical_bytes(self._bud_sign_payload(bud)),
                str(bud.get("sig", "")),
            ):
                cur_sha = _sha256_file(resolved)
                if cur_sha == reg_entry.get("content_sha256"):
                    return reg_entry

        inf_owner, _ = infer_space_meta(p_rel)
        final_owner = owner or bud.get("owner") or inf_owner
        bud["owner"] = final_owner

        if existing_id and existing_id in idx["buildings"] and idx["buildings"][existing_id].get("rel_path") == rel:
            building_id = existing_id
            final_origin = bud.get("origin") or origin
        else:
            idx["counters"]["bud"] = int(idx["counters"].get("bud", 0)) + 1
            date_tag = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
            building_id = existing_id if (existing_id and existing_id not in idx["buildings"]) else f"bud_{date_tag}_{secrets.token_hex(6)}"
            final_origin = bud.get("origin") or origin

        bud["building_id"] = building_id
        bud["origin"] = final_origin
        prov = bud.get("provenance")
        if not isinstance(prov, list):
            prov = []
        prov.append(
            {
                "ts": now_iso(),
                "event": event,
                "actor": actor,
                "rel_path": rel,
            }
        )
        bud["provenance"] = prov
        bud.pop("sig", None)
        bud["sig"] = ed25519.sign_hex(seed_hex, _canonical_bytes(self._bud_sign_payload(bud)))

        serialized = json.dumps(bud, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(resolved, serialized)
        sha = _sha256_bytes(serialized.encode("utf-8"))

        entry = {
            "building_id": building_id,
            "name": bud.get("name", resolved.stem),
            "tier": bud.get("tier", "infrastructure"),
            "facility_type": bud.get("facility_type", "custom"),
            "rel_path": rel,
            "owner": final_owner,
            "operator": bud.get("operator"),
            "allow_doll_will": bool(bud.get("allow_doll_will", False)),
            "origin": final_origin,
            "content_sha256": sha,
            "sig": bud["sig"],
            "updated_at": now_iso(),
        }
        idx["buildings"][building_id] = entry
        self._append_chain_unlocked(
            seed_hex,
            "SEAL_BUD",
            {
                "building_id": building_id,
                "name": entry["name"],
                "tier": entry["tier"],
                "facility_type": entry["facility_type"],
                "rel_path": rel,
                "owner": final_owner,
                "origin": final_origin,
                "event": event,
                "content_sha256": sha,
            },
        )
        return entry

    def seal_bud(
        self,
        file_path: Path,
        *,
        owner: Optional[str] = None,
        origin: str = "COMMANDER_BUILD",
        event: str = "BUILD",
        actor: str = "指挥官",
        force: bool = False,
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            res = self._seal_bud_unlocked(
                seed_hex,
                pub_hex,
                idx,
                Path(file_path),
                owner=owner,
                origin=origin,
                event=event,
                actor=actor,
                force=force,
            )
            self._save_index_unlocked(idx)
            return res

    def remove_bud(
        self,
        file_path: Path,
        *,
        building_id: Optional[str] = None,
        event: str = "REMOVE_BUD",
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            rel = self._rel(Path(file_path))
            target_id = building_id
            if not target_id:
                for bid, ent in list(idx["buildings"].items()):
                    if ent.get("rel_path") == rel:
                        target_id = bid
                        break
            if target_id and target_id in idx["buildings"]:
                removed = idx["buildings"].pop(target_id)
                self._append_chain_unlocked(
                    seed_hex,
                    "REMOVE_BUD",
                    {"building_id": target_id, "rel_path": rel, "event": event},
                )
                self._save_index_unlocked(idx)
                return {"removed": True, "building_id": target_id, "entry": removed}
            return {"removed": False, "rel_path": rel}

    # ---------------- Document / Memory / Log Non-Invasive Dual Sealing ----------------

    def _seal_doc_unlocked(
        self,
        seed_hex: str,
        pub_hex: str,
        idx: Dict[str, Any],
        file_path: Path,
        *,
        immutable: Optional[bool] = None,
        origin: str = "MCP",
        allow_immutable_override: bool = False,
    ) -> Dict[str, Any]:
        resolved = Path(file_path).resolve()
        rel = self._rel(resolved)
        if is_meta_rel(rel):
            return {"skipped": True, "rel_path": rel}
        if not resolved.is_file():
            raise FileNotFoundError(f"文档不存在: {resolved}")

        p_rel = self._rel(resolved.parent)
        if p_rel != "." and not is_meta_rel(p_rel) and p_rel not in idx["dirs"]:
            self._seal_dir_unlocked(seed_hex, pub_hex, idx, resolved.parent, origin=origin)

        sha = _sha256_file(resolved)
        existing = idx["docs"].get(rel)
        if existing:
            if (
                existing.get("immutable")
                and existing.get("content_sha256") != sha
                and not allow_immutable_override
            ):
                raise PermissionError(f"文档已封存为不可篡改（immutable=true）: {rel}")
            if (
                existing.get("content_sha256") == sha
                and (immutable is None or bool(existing.get("immutable")) == bool(immutable))
                and ed25519.verify_hex(
                    pub_hex,
                    _canonical_bytes(self._doc_sign_payload(existing)),
                    str(existing.get("sig", "")),
                )
            ):
                return existing
            doc_id = existing["doc_id"]
            version = int(existing.get("version", 1)) + (1 if existing.get("content_sha256") != sha else 0)
            final_immutable = bool(existing.get("immutable")) if immutable is None else bool(immutable)
            final_origin = existing.get("origin", origin)
        else:
            idx["counters"]["doc"] = int(idx["counters"].get("doc", 0)) + 1
            date_tag = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d")
            doc_id = f"doc_{date_tag}_{secrets.token_hex(6)}"
            version = 1
            final_immutable = (
                default_doc_immutable(rel, self.root) if immutable is None else bool(immutable)
            )
            final_origin = origin

        entry: Dict[str, Any] = {
            "doc_id": doc_id,
            "rel_path": rel,
            "content_sha256": sha,
            "immutable": final_immutable,
            "version": version,
            "origin": final_origin,
            "updated_at": now_iso(),
        }
        entry["sig"] = ed25519.sign_hex(seed_hex, _canonical_bytes(self._doc_sign_payload(entry)))
        idx["docs"][rel] = entry
        self._append_chain_unlocked(
            seed_hex,
            "SEAL_DOC",
            {
                "doc_id": doc_id,
                "rel_path": rel,
                "content_sha256": sha,
                "immutable": final_immutable,
                "version": version,
                "origin": final_origin,
            },
        )
        return entry

    def seal_doc(
        self,
        file_path: Path,
        *,
        immutable: Optional[bool] = None,
        origin: str = "MCP",
        allow_immutable_override: bool = False,
    ) -> Dict[str, Any]:
        with self.locked():
            seed_hex, pub_hex = self._ensure_keys_unlocked()
            idx = self._load_index_unlocked(pub_hex)
            res = self._seal_doc_unlocked(
                seed_hex,
                pub_hex,
                idx,
                Path(file_path),
                immutable=immutable,
                origin=origin,
                allow_immutable_override=allow_immutable_override,
            )
            self._save_index_unlocked(idx)
            return res

    # ---------------- Convenience Hooks for MCP Tools ----------------

    def maybe_seal_dir(self, dir_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.seal_dir(dir_path, **kwargs)
        except Exception:
            return None

    def maybe_seal_objct(self, file_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.seal_objct(file_path, **kwargs)
        except Exception:
            return None

    def maybe_move_objct(self, old_path: Path, new_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.move_objct(old_path, new_path, **kwargs)
        except Exception:
            return None

    def maybe_remove_objct(self, file_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.remove_objct(file_path, **kwargs)
        except Exception:
            return None

    def maybe_seal_bud(self, file_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.seal_bud(file_path, **kwargs)
        except Exception:
            return None

    def maybe_remove_bud(self, file_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.remove_bud(file_path, **kwargs)
        except Exception:
            return None

    def maybe_seal_doc(self, file_path: Path, **kwargs: Any) -> Optional[Dict[str, Any]]:
        if not self.is_enabled_for(self.root):
            return None
        try:
            return self.seal_doc(file_path, **kwargs)
        except Exception:
            return None

    # ---------------- Full Integrity Verification ----------------

    def verify_chain(self) -> Dict[str, Any]:
        pub_hex = self.get_public_key_hex()
        if not pub_hex or not self.chain_path.is_file():
            return {"ok": False, "error": "REGISTRY_NOT_INITIALIZED", "records": 0}
        prev_hash = "0" * 64
        count = 0
        with self.chain_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                s = line.strip()
                if not s:
                    continue
                rec = json.loads(s)
                if rec.get("prev_hash") != prev_hash:
                    return {"ok": False, "error": "CHAIN_LINK_BROKEN", "line": lineno}
                body = {k: rec[k] for k in ("seq", "ts", "prev_hash", "event", "payload")}
                exp_hash = _sha256_bytes(_canonical_bytes(body))
                if rec.get("record_hash") != exp_hash:
                    return {"ok": False, "error": "RECORD_HASH_MISMATCH", "line": lineno}
                if not ed25519.verify_hex(pub_hex, exp_hash.encode("ascii"), str(rec.get("sig", ""))):
                    return {"ok": False, "error": "RECORD_SIG_INVALID", "line": lineno}
                prev_hash = exp_hash
                count += 1
        return {"ok": True, "records": count, "head_hash": prev_hash}

    def _verify_tree_unlocked(self, *, include_chain: bool = False) -> Dict[str, Any]:
        """Shared tree verification for .deed, .objct, .bud, .mny, and docs. Caller MUST hold self.locked()."""
        pub_hex = self.get_public_key_hex()
        if not pub_hex or not self.index_path.is_file():
            return {
                "ok": False,
                "error": "REGISTRY_NOT_INITIALIZED",
                "message": "尚未执行创世封印（active_index.json 不存在）。",
                "scanned": {},
                "violations": [],
            }
        idx = self._load_index_unlocked(pub_hex)
        violations: List[Dict[str, Any]] = []
        chain_res: Optional[Dict[str, Any]] = None
        if include_chain:
            chain_res = self.verify_chain()
            if not chain_res.get("ok"):
                violations.append({"code": "CHAIN_BROKEN", "detail": chain_res})

        econ_utxos: Dict[str, Dict[str, Any]] = {}
        utxo_state_path = self.meta_dir / "economy" / "utxo_state.json"
        if utxo_state_path.is_file():
            try:
                econ_utxos = json.loads(utxo_state_path.read_text(encoding="utf-8")).get("active_utxos", {})
            except Exception:
                econ_utxos = {}

        doc_sha_to_paths: Dict[str, List[str]] = {}
        empty_sha = _sha256_bytes(b"")
        for d_rel, d_ent in idx["docs"].items():
            sha = d_ent.get("content_sha256")
            if sha and sha != empty_sha:
                doc_sha_to_paths.setdefault(sha, []).append(d_rel)

        scanned = {"dirs": 0, "objects": 0, "buildings": 0, "docs": 0, "mny": 0}

        for dirpath, dirnames, filenames in os.walk(self.root):
            cur = Path(dirpath)
            rel_cur = self._rel(cur)
            if rel_cur == "_meta" or is_meta_rel(rel_cur):
                dirnames[:] = []
                continue
            if rel_cur == ".":
                dirnames[:] = [d for d in sorted(dirnames) if d != "_meta"]
            else:
                dirnames.sort()
                scanned["dirs"] += 1
                reg_dir = idx["dirs"].get(rel_cur)
                deed_path = cur / DEED_FILENAME
                if not reg_dir or not deed_path.is_file():
                    violations.append(
                        {
                            "code": "UNREGISTERED_DIR",
                            "rel_path": rel_cur,
                            "reason": "目录缺少合法 .deed 或未在 active_index.json 注册",
                        }
                    )
                    dirnames[:] = []
                    continue
                try:
                    deed = json.loads(deed_path.read_text(encoding="utf-8"))
                    sig_ok = ed25519.verify_hex(
                        pub_hex,
                        _canonical_bytes(self._deed_sign_payload(deed)),
                        str(deed.get("sig", "")),
                    )
                    if not sig_ok or deed.get("rel_path") != rel_cur or deed.get("space_id") != reg_dir.get("space_id"):
                        violations.append(
                            {
                                "code": "TAMPERED_SEAL",
                                "asset_type": "dir",
                                "rel_path": rel_cur,
                                "reason": ".deed 地契签名或路径不匹配",
                            }
                        )
                except Exception as exc:
                    violations.append(
                        {
                            "code": "TAMPERED_SEAL",
                            "asset_type": "dir",
                            "rel_path": rel_cur,
                            "reason": f".deed 解析失败: {exc}",
                        }
                    )

            for fn in sorted(filenames):
                if fn == DEED_FILENAME or (fn.startswith(".") and fn.endswith(".tmp")):
                    continue
                fp = cur / fn
                f_rel = self._rel(fp)
                if fn.endswith(ITEM_EXT):
                    scanned["objects"] += 1
                    try:
                        obj = json.loads(fp.read_text(encoding="utf-8"))
                    except Exception:
                        violations.append(
                            {
                                "code": "UNREGISTERED_FILE",
                                "asset_type": "objct",
                                "rel_path": f_rel,
                                "reason": "非法或损坏的野生 .objct 文件",
                            }
                        )
                        continue
                    aid = obj.get("asset_id") if isinstance(obj, dict) else None
                    if aid and aid in idx["objects"]:
                        reg_obj = idx["objects"][aid]
                        if reg_obj.get("rel_path") != f_rel:
                            violations.append(
                                {
                                    "code": "CLONE_DETECTED",
                                    "asset_type": "objct",
                                    "asset_id": aid,
                                    "rel_path": f_rel,
                                    "original_rel_path": reg_obj.get("rel_path"),
                                    "reason": f".objct 克隆体：asset_id={aid} 已唯一注册于 {reg_obj.get('rel_path')}",
                                }
                            )
                        else:
                            sig_ok = ed25519.verify_hex(
                                pub_hex,
                                _canonical_bytes(self._objct_sign_payload(obj)),
                                str(obj.get("sig", "")),
                            )
                            sha_ok = _sha256_file(fp) == reg_obj.get("content_sha256")
                            if not sig_ok or not sha_ok:
                                violations.append(
                                    {
                                        "code": "TAMPERED_SEAL",
                                        "asset_type": "objct",
                                        "asset_id": aid,
                                        "rel_path": f_rel,
                                        "reason": ".objct 签名或内容哈希校验失败",
                                    }
                                )
                    else:
                        violations.append(
                            {
                                "code": "UNREGISTERED_FILE",
                                "asset_type": "objct",
                                "rel_path": f_rel,
                                "reason": "未注册的野生 .objct 物品",
                            }
                        )
                elif fn.endswith(BUD_EXT):
                    scanned["buildings"] += 1
                    try:
                        bud = json.loads(fp.read_text(encoding="utf-8"))
                    except Exception:
                        violations.append(
                            {
                                "code": "UNREGISTERED_FILE",
                                "asset_type": "bud",
                                "rel_path": f_rel,
                                "reason": "非法或损坏的野生 .bud 设施文件",
                            }
                        )
                        continue
                    bid = bud.get("building_id") if isinstance(bud, dict) else None
                    if bid and bid in idx["buildings"]:
                        reg_bud = idx["buildings"][bid]
                        if reg_bud.get("rel_path") != f_rel:
                            violations.append(
                                {
                                    "code": "CLONE_DETECTED",
                                    "asset_type": "bud",
                                    "building_id": bid,
                                    "rel_path": f_rel,
                                    "original_rel_path": reg_bud.get("rel_path"),
                                    "reason": f".bud 克隆体：building_id={bid} 已唯一注册于 {reg_bud.get('rel_path')}",
                                }
                            )
                        else:
                            sig_ok = ed25519.verify_hex(
                                pub_hex,
                                _canonical_bytes(self._bud_sign_payload(bud)),
                                str(bud.get("sig", "")),
                            )
                            sha_ok = _sha256_file(fp) == reg_bud.get("content_sha256")
                            if not sig_ok or not sha_ok:
                                violations.append(
                                    {
                                        "code": "TAMPERED_SEAL",
                                        "asset_type": "bud",
                                        "building_id": bid,
                                        "rel_path": f_rel,
                                        "reason": ".bud 设施签名或内容哈希校验失败",
                                    }
                                )
                    else:
                        violations.append(
                            {
                                "code": "UNREGISTERED_FILE",
                                "asset_type": "bud",
                                "rel_path": f_rel,
                                "reason": "未注册的野生 .bud 违建设施",
                            }
                        )
                elif fn.endswith(MNY_EXT):
                    scanned["mny"] += 1
                    try:
                        note = json.loads(fp.read_text(encoding="utf-8"))
                        uid = note.get("utxo_id") if isinstance(note, dict) else None
                    except Exception:
                        uid = None
                    if uid and uid in econ_utxos:
                        u_info = econ_utxos[uid]
                        reg_mny_path = u_info.get("file_path")
                        if reg_mny_path and Path(reg_mny_path).resolve() != fp.resolve():
                            violations.append(
                                {
                                    "code": "CLONE_DETECTED",
                                    "asset_type": "mny",
                                    "utxo_id": uid,
                                    "rel_path": f_rel,
                                    "reason": f".mny 票据复制双花嫌疑：utxo_id={uid}",
                                }
                            )
                    else:
                        violations.append(
                            {
                                "code": "UNREGISTERED_FILE",
                                "asset_type": "mny",
                                "rel_path": f_rel,
                                "reason": "未在 UTXO 账本登记的野生/伪造 .mny 票据",
                            }
                        )
                else:
                    scanned["docs"] += 1
                    sha = _sha256_file(fp)
                    reg_doc = idx["docs"].get(f_rel)
                    if reg_doc:
                        sig_ok = ed25519.verify_hex(
                            pub_hex,
                            _canonical_bytes(self._doc_sign_payload(reg_doc)),
                            str(reg_doc.get("sig", "")),
                        )
                        if not sig_ok or reg_doc.get("content_sha256") != sha:
                            violations.append(
                                {
                                    "code": "TAMPERED_SEAL",
                                    "asset_type": "doc",
                                    "doc_id": reg_doc.get("doc_id"),
                                    "immutable": bool(reg_doc.get("immutable")),
                                    "rel_path": f_rel,
                                    "reason": (
                                        "不可篡改记忆/实录被外部修改"
                                        if reg_doc.get("immutable")
                                        else "受保护文档被绕过 MCP 外部修改"
                                    ),
                                }
                            )
                    else:
                        orig_paths = doc_sha_to_paths.get(sha)
                        if orig_paths:
                            violations.append(
                                {
                                    "code": "CLONE_DETECTED",
                                    "asset_type": "doc",
                                    "rel_path": f_rel,
                                    "original_rel_path": orig_paths[0],
                                    "reason": f"检测到受保护记忆/文档的克隆副本（原件：{orig_paths[0]}）",
                                }
                            )
                        else:
                            violations.append(
                                {
                                    "code": "UNREGISTERED_FILE",
                                    "asset_type": "doc",
                                    "rel_path": f_rel,
                                    "reason": "未在注册表登记的野生文件",
                                }
                            )

        result: Dict[str, Any] = {
            "ok": len(violations) == 0,
            "root": str(self.root),
            "scanned": scanned,
            "registered": {
                "dirs": len(idx["dirs"]),
                "objects": len(idx["objects"]),
                "buildings": len(idx["buildings"]),
                "docs": len(idx["docs"]),
            },
            "violation_count": len(violations),
            "violations": violations,
        }
        if include_chain:
            result["chain"] = chain_res
        return result

    def verify_integrity(self) -> Dict[str, Any]:
        """Read-only full audit of registry chain, dirs, .objct, .bud, .mny, and docs."""
        with self.locked():
            return self._verify_tree_unlocked(include_chain=True)
