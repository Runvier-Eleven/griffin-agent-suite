#!/usr/bin/env python3
"""知识库 JSONL 入库 CLI（SQLite FTS5 单文件库，可选 sqlite-vec 向量索引）。

FTS-only 示例：
  python3 scripts/kb_service/ingest.py --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db --fts-only

向量补建示例（台式机 / API 环境）：
  EMBED_PROVIDER=local EMBED_MODEL=BAAI/bge-m3 python3 scripts/kb_service/ingest.py --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db --with-embeddings
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from db import (  # noqa: E402
    build_search_text,
    connect_db,
    create_vec_table,
    delete_vec_row,
    ensure_schema,
    get_meta,
    insert_vec_row,
    load_sqlite_vec,
    set_meta,
    speakers_index,
    sqlite_vec_available,
    vec_table_exists,
)
from embedder import (  # noqa: E402
    Embedder,
    EmbedderError,
    FTSOnlyEmbedder,
    get_embedder,
    provider_name,
)

CHUNK_FILES = (
    "story_chunks.jsonl",
    "character_memory_chunks.jsonl",
    "character_style_chunks.jsonl",
    "summary_chunks.jsonl",
)


def iter_input_chunks(input_dir: Path) -> Iterator[dict]:
    found_any = False
    for filename in CHUNK_FILES:
        path = input_dir / filename
        if not path.exists():
            continue
        found_any = True
        with path.open("r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"{path}:{line_no} JSON 解析失败: {exc}"
                    ) from exc
                yield obj
    if not found_any:
        raise FileNotFoundError(f"输入目录中未找到任何切片 JSONL 文件: {input_dir}")


class Ingestor:
    def __init__(
        self,
        *,
        game: str,
        input_dir: Path,
        db_path: Path,
        with_embeddings: bool = False,
        embedder: Optional[Embedder] = None,
        embed_batch_size: int = 32,
        commit_every: int = 1000,
    ) -> None:
        self.game = game
        self.input_dir = input_dir
        self.db_path = db_path
        self.with_embeddings = with_embeddings
        self.embed_batch_size = max(1, int(embed_batch_size))
        self.commit_every = max(1, int(commit_every))
        if with_embeddings:
            self.embedder = embedder or get_embedder()
            if isinstance(self.embedder, FTSOnlyEmbedder) or getattr(
                self.embedder, "provider", "fts_only"
            ) in ("fts_only", "fts", "none", ""):
                raise EmbedderError(
                    "--with-embeddings 需要非 fts_only 的 Embedding 通道；"
                    "请设置 EMBED_PROVIDER=openai_compat 或 local，"
                    "并配置对应环境变量。"
                )
        else:
            self.embedder = embedder or FTSOnlyEmbedder()

        self.conn = connect_db(db_path)
        self.vec_loaded = load_sqlite_vec(self.conn)
        ensure_schema(self.conn)
        set_meta(self.conn, "game", game)
        set_meta(self.conn, "embed_provider", getattr(self.embedder, "provider", "fts_only"))
        embed_model = getattr(self.embedder, "model_name", None) or getattr(self.embedder, "model", None)
        if with_embeddings and embed_model:
            set_meta(self.conn, "embed_model", str(embed_model))
        self._embed_t0: Optional[float] = None
        self._last_progress_at = 0
        self.existing: Dict[str, Tuple[int, str]] = {
            row["chunk_id"]: (int(row["id"]), row["content_hash"])
            for row in self.conn.execute(
                "SELECT id, chunk_id, content_hash FROM chunks"
            )
        }
        self.vec_ids: Set[int] = set()
        if vec_table_exists(self.conn):
            if not self.vec_loaded:
                print(
                    "[warn] 数据库含 chunks_vec 向量表，但当前环境未安装 sqlite-vec；"
                    "增量入库仅维护 FTS 部分。",
                    file=sys.stderr,
                )
            else:
                try:
                    self.vec_ids = {
                        int(r[0])
                        for r in self.conn.execute("SELECT rowid FROM chunks_vec")
                    }
                except Exception:
                    self.vec_ids = set()
        self.vec_dim = 0
        try:
            self.vec_dim = int(get_meta(self.conn, "vector_dim", "0") or 0)
        except ValueError:
            self.vec_dim = 0
        self.pending_vec: List[Tuple[int, str]] = []
        self.stats = {
            "read": 0,
            "inserted": 0,
            "updated": 0,
            "skipped": 0,
            "embedded": 0,
            "skipped_embedding": 0,
        }

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def ingest_scenes(self) -> int:
        """将 data/ir/{game}/scenes_cn.jsonl 与 scene_source_map.json 写入 scenes 表，
        使单文件 SQLite 知识库支持自包含的 `get_scene_text(scene_id)` 原文直取。
        """
        workspace = THIS_DIR.parent.parent
        ir_dir = workspace / "data" / "ir" / self.game
        scenes_path = ir_dir / "scenes_cn.jsonl"
        if not scenes_path.exists():
            return 0
        src_map_path = ir_dir / "scene_source_map.json"
        src_map = {}
        if src_map_path.exists():
            src_map = json.loads(src_map_path.read_text(encoding="utf-8"))

        count = 0
        sql = (
            "INSERT INTO scenes("
            "scene_id, game, unit_id, unit_title, section_index, section_title, "
            "timeline_order, source_rel_path, start_line, end_line, text_raw, text_norm"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(scene_id) DO UPDATE SET "
            "source_rel_path=excluded.source_rel_path, "
            "start_line=excluded.start_line, "
            "end_line=excluded.end_line, "
            "text_raw=excluded.text_raw, "
            "text_norm=excluded.text_norm"
        )
        with scenes_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                sc = json.loads(line)
                sid = sc.get("scene_id") or ""
                if not sid:
                    continue
                raw_lines = []
                norm_lines = []
                for t in sc.get("turns") or []:
                    sr = t.get("speaker_raw")
                    sn = t.get("speaker_norm") or sr
                    tr = str(t.get("text_raw") or "").strip()
                    tn = str(t.get("text_norm") if t.get("text_norm") not in (None, "") else tr).strip()
                    raw_lines.append(f"{sr}: {tr}" if sr else tr)
                    norm_lines.append(f"{sn}：{tn}" if sn else tn)
                info = src_map.get(sid) or {}
                self.conn.execute(
                    sql,
                    (
                        sid,
                        sc.get("game") or self.game,
                        sc.get("unit_id") or "",
                        sc.get("unit_title_raw") or "",
                        int(sc.get("section_index") or 0),
                        sc.get("section_title_raw") or "",
                        int(sc.get("timeline_order") or 0),
                        info.get("source_rel_path") or sc.get("source_rel_path"),
                        int(info["start_line"]) if info.get("start_line") is not None else None,
                        int(info["end_line"]) if info.get("end_line") is not None else None,
                        "\n".join(raw_lines),
                        "\n".join(norm_lines),
                    ),
                )
                count += 1
        set_meta(self.conn, "scene_count", str(count))
        self.conn.commit()
        return count

    def _flush_vectors(self) -> None:
        if not self.pending_vec:
            return
        if not self.with_embeddings:
            self.pending_vec.clear()
            return
        if self._embed_t0 is None:
            self._embed_t0 = time.time()
        texts = [t for _rid, t in self.pending_vec]
        vectors = self.embedder.embed_texts(texts)
        if not vectors:
            self.pending_vec.clear()
            return
        dim = len(vectors[0])
        if not vec_table_exists(self.conn):
            self.vec_loaded = load_sqlite_vec(self.conn) or self.vec_loaded
            if not self.vec_loaded:
                raise RuntimeError(
                    "写入向量需要 sqlite-vec。请执行：pip install sqlite-vec"
                )
            create_vec_table(self.conn, dim)
            self.vec_dim = dim
        elif self.vec_dim and dim != self.vec_dim:
            raise RuntimeError(
                f"向量维度不一致：数据库为 {self.vec_dim}，当前模型输出 {dim}"
            )
        for (rowid, _text), vec in zip(self.pending_vec, vectors):
            delete_vec_row(self.conn, rowid)
            insert_vec_row(self.conn, rowid, vec)
            self.vec_ids.add(rowid)
            self.stats["embedded"] += 1
        self.pending_vec.clear()
        set_meta(self.conn, "vector_dim", str(dim))
        self.conn.commit()
        done = self.stats["embedded"]
        if done - self._last_progress_at >= 1000:
            self._last_progress_at = done
            elapsed = max(1e-3, time.time() - self._embed_t0)
            rate = done / elapsed
            total_chunks = max(1, len(self.existing))
            remaining = max(0, total_chunks - len(self.vec_ids))
            eta = int(remaining / rate) if rate > 0 else 0
            print(
                f"[embed] {len(self.vec_ids)}/{total_chunks} "
                f"({len(self.vec_ids) * 100.0 / total_chunks:.1f}%) "
                f"{rate:.1f} chunks/s ETA {eta}s",
                file=sys.stderr,
                flush=True,
            )

    def _queue_vector(self, rowid: int, text: str) -> None:
        if not self.with_embeddings:
            return
        if rowid in self.vec_ids:
            self.stats["skipped_embedding"] += 1
            return
        if any(r == rowid for r, _ in self.pending_vec):
            return
        self.pending_vec.append((rowid, text))
        if len(self.pending_vec) >= self.embed_batch_size:
            self._flush_vectors()

    def _values(self, ch: dict) -> tuple:
        speakers = ch.get("speakers") or []
        if not isinstance(speakers, list):
            speakers = [str(speakers)]
        text = str(ch.get("text") or "")
        ch_count = ch.get("char_count")
        return (
            str(ch.get("chunk_id") or ""),
            str(ch.get("content_hash") or ""),
            str(ch.get("game") or self.game),
            str(ch.get("view") or ""),
            str(ch.get("category") or "other"),
            str(ch.get("unit_id") or ""),
            str(ch.get("unit_title") or ""),
            str(ch.get("section_title") or ""),
            int(ch.get("timeline_order") or 0),
            json.dumps(speakers, ensure_ascii=False),
            speakers_index(speakers),
            ch.get("primary_character"),
            str(ch.get("lang") or "cn"),
            text,
            int(ch_count if ch_count is not None else len(text)),
            ch.get("scene_id"),
            ch.get("source_rel_path"),
            int(ch["start_line"]) if ch.get("start_line") is not None else None,
            int(ch["end_line"]) if ch.get("end_line") is not None else None,
        )

    def ingest(self) -> dict:
        t0 = time.time()
        cols = [
            "chunk_id", "content_hash", "game", "view", "category",
            "unit_id", "unit_title", "section_title", "timeline_order",
            "speakers", "speakers_index", "primary_character", "lang",
            "text", "char_count",
            "scene_id", "source_rel_path", "start_line", "end_line",
        ]
        marks = ", ".join("?" for _ in cols)
        insert_sql = "INSERT INTO chunks(" + ", ".join(cols) + ") VALUES (" + marks + ")"
        update_cols = cols[1:]
        update_sql = "UPDATE chunks SET " + ", ".join(c + " = ?" for c in update_cols) + " WHERE id = ?"
        pending_commit = 0

        for ch in iter_input_chunks(self.input_dir):
            self.stats["read"] += 1
            values = self._values(ch)
            chunk_id = values[0]
            content_hash = values[1]
            text = values[13]
            search_text = build_search_text(text)
            known = self.existing.get(chunk_id)

            if known is not None:
                rowid, old_hash = known
                if old_hash == content_hash:
                    if self.with_embeddings and rowid not in self.vec_ids:
                        self._queue_vector(rowid, text)
                    else:
                        self.stats["skipped"] += 1
                    continue
                self.conn.execute(update_sql, values[1:] + (rowid,))
                self.conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (rowid,))
                self.conn.execute(
                    "INSERT INTO chunks_fts(rowid, search_text) VALUES (?, ?)",
                    (rowid, search_text),
                )
                self.existing[chunk_id] = (rowid, content_hash)
                self.stats["updated"] += 1
                if self.with_embeddings:
                    delete_vec_row(self.conn, rowid)
                    self.vec_ids.discard(rowid)
                    self._queue_vector(rowid, text)
            else:
                cur = self.conn.execute(insert_sql, values)
                rowid = int(cur.lastrowid)
                self.conn.execute(
                    "INSERT INTO chunks_fts(rowid, search_text) VALUES (?, ?)",
                    (rowid, search_text),
                )
                self.existing[chunk_id] = (rowid, content_hash)
                self.stats["inserted"] += 1
                if self.with_embeddings:
                    self._queue_vector(rowid, text)

            pending_commit += 1
            if pending_commit >= self.commit_every:
                self.conn.commit()
                pending_commit = 0

        self._flush_vectors()
        self.conn.commit()

        scenes_ingested = self.ingest_scenes()

        total = int(self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        views = {
            r[0]: int(r[1])
            for r in self.conn.execute(
                "SELECT view, COUNT(*) FROM chunks GROUP BY view ORDER BY view"
            )
        }
        vec_count = 0
        if vec_table_exists(self.conn) and self.vec_loaded:
            try:
                vec_count = int(self.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0])
            except Exception:
                vec_count = 0
        set_meta(self.conn, "chunk_count", str(total))
        self.conn.commit()
        result = {
            "game": self.game,
            "db_path": str(self.db_path),
            "input_dir": str(self.input_dir),
            "mode": "with_embeddings" if self.with_embeddings else "fts_only",
            "embed_provider": provider_name(),
            "stats": self.stats,
            "total_chunks": total,
            "scenes_ingested": scenes_ingested,
            "views": views,
            "has_vectors": vec_count > 0,
            "vector_count": vec_count,
            "db_size_bytes": self.db_path.stat().st_size,
            "elapsed_sec": round(time.time() - t0, 2),
        }
        return result


def main(argv=None) -> int:
    workspace = THIS_DIR.parent.parent
    parser = argparse.ArgumentParser(description="GFL 知识库 SQLite 入库工具")
    parser.add_argument("--game", required=True, choices=("gfl1", "gfl2"))
    parser.add_argument("--input-dir", default=None, help="切片 JSONL 所在目录")
    parser.add_argument("--db-path", default=None, help="输出单文件 SQLite 数据库路径")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--fts-only", action="store_true", help="仅建立 FTS5 全文索引（默认）")
    group.add_argument("--with-embeddings", action="store_true", help="同时建立 sqlite-vec 向量索引")
    parser.add_argument("--embed-batch-size", type=int, default=None)
    args = parser.parse_args(argv)

    input_dir = Path(args.input_dir) if args.input_dir else workspace / "data" / "kb_export" / args.game
    db_path = Path(args.db_path) if args.db_path else workspace / "data" / "kb_export" / f"{args.game}_kb.db"
    if not input_dir.is_dir():
        print(f"[error] 输入目录不存在: {input_dir}", file=sys.stderr)
        return 2
    with_embeddings = bool(args.with_embeddings)
    if with_embeddings and not sqlite_vec_available():
        print(
            "[error] --with-embeddings 需要可选依赖 sqlite-vec：pip install sqlite-vec",
            file=sys.stderr,
        )
        return 2
    batch_size = args.embed_batch_size
    if batch_size is None:
        batch_size = int(__import__("os").environ.get("EMBED_BATCH_SIZE") or 32)

    try:
        ingestor = Ingestor(
            game=args.game,
            input_dir=input_dir,
            db_path=db_path,
            with_embeddings=with_embeddings,
            embed_batch_size=batch_size,
        )
    except (EmbedderError, RuntimeError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    try:
        result = ingestor.ingest()
    except (EmbedderError, RuntimeError, ValueError) as exc:
        print(f"[error] 入库失败: {exc}", file=sys.stderr)
        return 2
    finally:
        ingestor.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
