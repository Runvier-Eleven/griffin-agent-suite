#!/usr/bin/env python3
"""程序化清洗《少女前线》剧情电子书合集，并生成保留 TXT 的 SHA-256 基线。

模式：
  --dry-run  仅扫描并输出统计/异常，不删除任何文件（存在未匹配文件时退出码非 0）
  --execute  再次校验后初始化派生目录，删除目标文件
  --verify   校验清洗结果、UTF-8/非空，并生成 data/ir/raw_manifest_sha256.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve()
WORKSPACE = SCRIPT_PATH.parent.parent
CORPUS = WORKSPACE / "02_全剧情电子书合集_EPUB_PDF_TXT"
MANIFEST_PATH = WORKSPACE / "data" / "ir" / "raw_manifest_sha256.json"

GAMES = ("gfl1", "gfl2")

# 顺序很重要：长后缀优先，避免 .ja-en.txt 被误判。
DELETE_SUFFIXES = (
    ".ja-en.txt",
    ".ko-en.txt",
    ".ja.txt",
    ".ko.txt",
    ".pdf",
    ".epub",
)
KEEP_SUFFIXES = (
    ".cn-en.txt",
    ".cn.txt",
    ".en.txt",
)

DERIVED_DIRS = (
    "archive",
    "scripts",
    "data/ir/gfl1",
    "data/ir/gfl2",
    "data/characters/gfl1",
    "data/characters/gfl2",
    "data/roleplay/gfl1",
    "data/roleplay/gfl2",
    "data/lora/gfl1",
    "data/lora/gfl2",
)


def fmt_bytes(n: int) -> str:
    """以字节和 MiB 显示大小。"""
    return f"{n:,} B ({n / (1024 * 1024):.2f} MiB)"


def classify_file(path: Path):
    """返回 (action, label, game, unit_id, lang) 或 (None, reason, ...)。

    action: 'delete' | 'keep' | None
    label:  删除/保留的具体后缀标签，例如 'pdf'、'ja.txt'、'cn-en.txt'
    """
    rel = path.relative_to(CORPUS)
    parts = rel.parts
    if len(parts) != 3:
        return None, f"非预期目录层级: {rel.as_posix()}", None, None, None
    game, unit_id, filename = parts
    if game not in GAMES:
        return None, f"非预期作品目录: {rel.as_posix()}", game, None, None
    if not filename.startswith(unit_id + "."):
        return None, f"文件名前缀与单元目录不一致: {rel.as_posix()}", game, unit_id, None

    for suffix in DELETE_SUFFIXES:
        if filename.endswith(suffix):
            return "delete", suffix[1:], game, unit_id, suffix[1:]
    for suffix in KEEP_SUFFIXES:
        if filename.endswith(suffix):
            lang = suffix[1:-len(".txt")]  # cn / en / cn-en
            return "keep", lang, game, unit_id, lang
    return None, f"未匹配扩展名/语言标签: {rel.as_posix()}", game, unit_id, None


def scan_corpus():
    """扫描合集目录；返回统计、分类条目和异常列表。"""
    if not CORPUS.is_dir():
        raise SystemExit(f"错误：未找到合集目录 {CORPUS}")

    entries = []  # (path, action, label, game, unit_id, lang, size)
    unmatched = []

    for dirpath, dirnames, filenames in os.walk(CORPUS):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                unmatched.append((path, "非普通文件或符号链接"))
                continue
            action, label, game, unit_id, lang = classify_file(path)
            if action is None:
                unmatched.append((path, label))
                continue
            entries.append(
                (path, action, label, game, unit_id, lang, path.stat().st_size)
            )

    delete_stats = {}  # (game, label) -> [count, bytes]
    keep_stats = {}
    for _path, action, label, game, _unit, _lang, size in entries:
        bucket = delete_stats if action == "delete" else keep_stats
        key = (game, label)
        if key not in bucket:
            bucket[key] = [0, 0]
        bucket[key][0] += 1
        bucket[key][1] += size

    return entries, unmatched, delete_stats, keep_stats


def print_stats(entries, delete_stats, keep_stats):
    total_del_count = total_del_bytes = 0
    total_keep_count = total_keep_bytes = 0

    print("\n=== 拟删除文件统计 ===")
    print(f"{'作品':<6} {'类型':<12} {'数量':>8} {'体积':>24}")
    labels = ["pdf", "epub", "ja.txt", "ja-en.txt", "ko.txt", "ko-en.txt"]
    for game in (*GAMES, "合计"):
        for label in labels:
            if game == "合计":
                count = sum(delete_stats.get((g, label), [0, 0])[0] for g in GAMES)
                size = sum(delete_stats.get((g, label), [0, 0])[1] for g in GAMES)
            else:
                count, size = delete_stats.get((game, label), [0, 0])
            if count == 0:
                continue
            print(f"{game:<6} {label:<12} {count:>8,} {fmt_bytes(size):>24}")
            if game == "合计":
                total_del_count += count
                total_del_bytes += size
    for game in GAMES:
        c = sum(v[0] for (g, _), v in delete_stats.items() if g == game)
        b = sum(v[1] for (g, _), v in delete_stats.items() if g == game)
        print(f"  - {game} 删除小计: {c:,} 个 / {fmt_bytes(b)}")
    print(f"删除总计: {total_del_count:,} 个 / {fmt_bytes(total_del_bytes)}")

    print("\n=== 拟保留文件统计 ===")
    print(f"{'作品':<6} {'类型':<12} {'数量':>8} {'体积':>24}")
    labels_keep = [("cn", "cn.txt"), ("en", "en.txt"), ("cn-en", "cn-en.txt")]
    for game in (*GAMES, "合计"):
        for key, label in labels_keep:
            if game == "合计":
                count = sum(keep_stats.get((g, key), [0, 0])[0] for g in GAMES)
                size = sum(keep_stats.get((g, key), [0, 0])[1] for g in GAMES)
            else:
                count, size = keep_stats.get((game, key), [0, 0])
            if count == 0:
                continue
            print(f"{game:<6} {label:<12} {count:>8,} {fmt_bytes(size):>24}")
            if game == "合计":
                total_keep_count += count
                total_keep_bytes += size
    for game in GAMES:
        c = sum(v[0] for (g, _), v in keep_stats.items() if g == game)
        b = sum(v[1] for (g, _), v in keep_stats.items() if g == game)
        print(f"  - {game} 保留小计: {c:,} 个 / {fmt_bytes(b)}")
    print(f"保留总计: {total_keep_count:,} 个 / {fmt_bytes(total_keep_bytes)}")

    print(f"\n扫描文件总数: {len(entries) + 0:,}（已匹配）")
    print(
        f"预计清洗后剩余: {total_keep_count:,} 个 / {fmt_bytes(total_keep_bytes)}；"
        f"预计释放空间: {fmt_bytes(total_del_bytes)}"
    )
    return total_del_count, total_del_bytes, total_keep_count, total_keep_bytes


def report_unmatched(unmatched):
    if not unmatched:
        print("\n未匹配（异常）文件数: 0")
        return 0
    print(f"\n未匹配（异常）文件数: {len(unmatched)}")
    for path, reason in unmatched:
        try:
            rel = path.relative_to(WORKSPACE).as_posix()
        except ValueError:
            rel = str(path)
        print(f"  - {rel}  [{reason}]")
    return len(unmatched)


def ensure_dirs():
    created = []
    for rel in DERIVED_DIRS:
        d = WORKSPACE / rel
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            created.append(rel + "/")
    print(f"\n已确保派生目录存在（新建 {len(created)} 个）:")
    for rel in DERIVED_DIRS:
        print(f"  - {rel}/")
    return created


def cmd_dry_run():
    entries, unmatched, delete_stats, keep_stats = scan_corpus()
    print_stats(entries, delete_stats, keep_stats)
    n_bad = report_unmatched(unmatched)
    if n_bad > 0:
        print("\n[dry-run] 存在未匹配文件，中止；未删除任何文件。", file=sys.stderr)
        return 2
    print("\n[dry-run] 校验通过，未删除任何文件。")
    return 0


def cmd_execute():
    entries, unmatched, delete_stats, keep_stats = scan_corpus()
    n_bad = report_unmatched(unmatched)
    if n_bad > 0:
        print("\n[execute] 存在未匹配文件，拒绝执行删除。", file=sys.stderr)
        return 2

    print(f"\n[execute] 预检通过：待删除 {sum(1 for e in entries if e[1] == 'delete'):,} 个，"
          f"保留 {sum(1 for e in entries if e[1] == 'keep'):,} 个。")
    ensure_dirs()

    deleted_count = 0
    deleted_bytes = 0
    corpus_resolved = CORPUS.resolve()
    for path, action, _label, _game, _unit, _lang, size in entries:
        if action != "delete":
            continue
        resolved = path.resolve()
        if corpus_resolved not in resolved.parents:
            raise SystemExit(f"安全校验失败，拒绝删除合集外路径: {path}")
        path.unlink()
        deleted_count += 1
        deleted_bytes += size

    print(
        f"\n[execute] 实际删除: {deleted_count:,} 个文件，"
        f"释放空间: {fmt_bytes(deleted_bytes)}。"
    )
    print("[execute] 完成；保留文件未做任何修改。")
    return 0


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_empty_unit_dirs():
    empties = []
    if not CORPUS.is_dir():
        return empties
    for game in GAMES:
        gdir = CORPUS / game
        if not gdir.is_dir():
            continue
        for unit in sorted(gdir.iterdir()):
            if unit.is_dir() and not any(unit.iterdir()):
                empties.append(unit.relative_to(WORKSPACE).as_posix())
    return empties


def cmd_verify():
    entries, unmatched, _delete_stats, _keep_stats = scan_corpus()

    deleted_remaining = [(p, label) for p, a, label, *_ in entries if a == "delete"]
    kept_entries = [e for e in entries if e[1] == "keep"]

    print("=== 残留检查 ===")
    residual_by_label = Counter(label for _p, label in deleted_remaining)
    for label in ["pdf", "epub", "ja.txt", "ja-en.txt", "ko.txt", "ko-en.txt"]:
        print(f"  - 残留 {label}: {residual_by_label.get(label, 0)}")
    print(f"  - 未匹配（异常）文件: {len(unmatched)}")
    for path, reason in unmatched:
        print(f"      {path.relative_to(WORKSPACE).as_posix()} [{reason}]")

    failures = []
    if deleted_remaining:
        failures.append(f"仍存在 {len(deleted_remaining)} 个应删除文件")
    if unmatched:
        failures.append(f"存在 {len(unmatched)} 个未匹配文件")

    print("\n=== 保留 TXT 校验 ===")
    records = []
    nonempty_ok = 0
    utf8_ok = 0
    total_keep_bytes = 0
    for path, _action, _label, game, unit_id, lang, size in kept_entries:
        data = path.read_bytes()
        if len(data) > 0 and len(data) == size:
            nonempty_ok += 1
        else:
            failures.append(f"保留文件为空或大小变化: {path}")
        try:
            data.decode("utf-8", errors="strict")
            utf8_ok += 1
        except UnicodeDecodeError as exc:
            failures.append(f"UTF-8 解码失败: {path} ({exc})")
        total_keep_bytes += size
        records.append(
            {
                "rel_path": path.relative_to(WORKSPACE).as_posix(),
                "game": game,
                "unit_id": unit_id,
                "lang": lang,
                "size_bytes": size,
                "sha256": sha256_bytes(data),
            }
        )

    total = len(kept_entries)
    print(f"  - 保留 TXT 总数: {total:,}")
    print(f"  - 非空 (size > 0) 通过: {nonempty_ok:,}/{total:,}"
          f" ({nonempty_ok / total * 100:.2f}%)" if total else "  - 无保留文件")
    print(f"  - 严格 UTF-8 解码通过: {utf8_ok:,}/{total:,}"
          f" ({utf8_ok / total * 100:.2f}%)" if total else "  - 无保留文件")
    print(f"  - 保留文件总体积: {fmt_bytes(total_keep_bytes)}")

    empties = find_empty_unit_dirs()
    print(f"\n=== 空单元目录检查 ===\n  - 空单元目录数: {len(empties)}")
    for rel in empties:
        print(f"      {rel}")

    if failures:
        print("\n[verify] 校验失败：", file=sys.stderr)
        for msg in failures:
            print(f"  - {msg}", file=sys.stderr)
        return 1

    records.sort(key=lambda r: r["rel_path"])
    manifest = {
        "schema": "raw_manifest_sha256/v1",
        "source_root": CORPUS.relative_to(WORKSPACE).as_posix() + "/",
        "hash_algorithm": "SHA-256",
        "encoding": "utf-8",
        "file_count": len(records),
        "total_bytes": total_keep_bytes,
        "files": records,
    }
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"\n=== 基线清单 ===\n  - 已写入: {MANIFEST_PATH}\n"
        f"  - 条目数: {manifest['file_count']:,}\n"
        f"  - 总体积: {fmt_bytes(manifest['total_bytes'])}"
    )
    print("\n[verify] 全部检查通过。")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="程序化清洗少女前线剧情合集并生成 SHA-256 基线清单"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="预览统计与异常，不删除")
    group.add_argument("--execute", action="store_true", help="校验后删除目标文件")
    group.add_argument("--verify", action="store_true", help="校验并生成 SHA-256 基线")
    args = parser.parse_args(argv)

    if args.dry_run:
        return cmd_dry_run()
    if args.execute:
        return cmd_execute()
    if args.verify:
        return cmd_verify()
    return 1


if __name__ == "__main__":
    sys.exit(main())
