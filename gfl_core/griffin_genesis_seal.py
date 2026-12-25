#!/usr/bin/env python3
"""Genesis Sealing CLI for Griffin Home root directory.

Losslessly assigns unique GENESIS IDs and Ed25519 seals to all existing valid
directories (`.deed`), `.objct` items, and memories/diaries/transcripts/rules/logs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from griffin_registry import (  # noqa: E402
    BUD_EXT,
    DEED_FILENAME,
    DEFAULT_GRIFFIN_ROOT,
    ITEM_EXT,
    MNY_EXT,
    RegistryManager,
    _atomic_write_text,
    _canonical_bytes,
    _sha256_bytes,
    default_doc_immutable,
    is_meta_rel,
    now_iso,
)


def run_genesis_seal(
    griffin_root: Optional[Path] = None,
    *,
    apply: bool = False,
) -> Dict[str, Any]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    if not root.is_dir():
        return {"ok": False, "error": "ROOT_NOT_FOUND", "message": f"目录不存在: {root}"}

    dirs_found: List[Path] = []
    objcts_found: List[Path] = []
    buds_found: List[Path] = []
    docs_found: List[Path] = []
    mny_found: List[Path] = []

    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        rel_cur = "." if cur == root else cur.relative_to(root).as_posix()
        if rel_cur == "_meta" or is_meta_rel(rel_cur):
            dirnames[:] = []
            continue
        if rel_cur == ".":
            dirnames[:] = [d for d in sorted(dirnames) if d != "_meta"]
        else:
            dirnames.sort()
            dirs_found.append(cur)

        for fn in sorted(filenames):
            if fn == DEED_FILENAME or (fn.startswith(".") and fn.endswith(".tmp")):
                continue
            fp = cur / fn
            if fn.endswith(ITEM_EXT):
                objcts_found.append(fp)
            elif fn.endswith(BUD_EXT):
                buds_found.append(fp)
            elif fn.endswith(MNY_EXT):
                mny_found.append(fp)
            else:
                docs_found.append(fp)

    summary: Dict[str, Any] = {
        "ok": True,
        "mode": "apply" if apply else "dry_run",
        "root": str(root),
        "counts": {
            "dirs": len(dirs_found),
            "objects": len(objcts_found),
            "buildings": len(buds_found),
            "docs": len(docs_found),
            "docs_immutable": sum(
                1 for p in docs_found if default_doc_immutable(p.relative_to(root).as_posix(), root)
            ),
            "mny_economy_managed": len(mny_found),
        },
    }

    if not apply:
        summary["sample_dirs"] = [p.relative_to(root).as_posix() for p in dirs_found[:15]]
        summary["objects"] = [p.relative_to(root).as_posix() for p in objcts_found]
        summary["immutable_docs"] = [
            p.relative_to(root).as_posix()
            for p in docs_found
            if default_doc_immutable(p.relative_to(root).as_posix(), root)
        ]
        return summary

    reg = RegistryManager(griffin_root=root)
    with reg.locked():
        seed_hex, pub_hex = reg._ensure_keys_unlocked()
        idx = reg._load_index_unlocked(pub_hex)

        for d in dirs_found:
            reg._seal_dir_unlocked(seed_hex, pub_hex, idx, d, origin="GENESIS")

        for obj_p in objcts_found:
            reg._seal_objct_unlocked(
                seed_hex, pub_hex, idx, obj_p, origin="GENESIS", event="GENESIS_SEAL"
            )

        for bud_p in buds_found:
            reg._seal_bud_unlocked(
                seed_hex, pub_hex, idx, bud_p, origin="GENESIS", event="GENESIS_SEAL"
            )

        for doc_p in docs_found:
            rel = doc_p.relative_to(root).as_posix()
            imm = default_doc_immutable(rel, root)
            reg._seal_doc_unlocked(
                seed_hex,
                pub_hex,
                idx,
                doc_p,
                immutable=imm,
                origin="GENESIS",
                allow_immutable_override=True,
            )

        reg._save_index_unlocked(idx)

        manifest = {
            "version": "1.0",
            "sealed_at": now_iso(),
            "root": str(root),
            "public_key_hex": pub_hex,
            "counts": summary["counts"],
            "index_sha256": _sha256_bytes(_canonical_bytes(idx)),
        }
        _atomic_write_text(
            reg.genesis_manifest_path,
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
        summary["genesis_manifest_path"] = str(reg.genesis_manifest_path)
        summary["public_key_hex"] = pub_hex
        summary["index_sha256"] = manifest["index_sha256"]

    return summary


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="格里芬存量资产创世封印工具（Genesis Sealing）")
    p.add_argument("--root", type=Path, default=DEFAULT_GRIFFIN_ROOT)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true", help="仅预演扫描，不写入任何文件")
    g.add_argument("--apply", action="store_true", help="正式执行创世封印")
    args = p.parse_args(argv)

    res = run_genesis_seal(griffin_root=args.root, apply=bool(args.apply))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
