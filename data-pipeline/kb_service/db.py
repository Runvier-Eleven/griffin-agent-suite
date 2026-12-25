#!/usr/bin/env python3
"""单文件 SQLite 混合检索引擎（FTS5 中文 bigram/英文混合分词 + 可选 sqlite-vec + RRF）。

仅依赖 Python 3 标准库即可运行 FTS-only 模式；sqlite-vec / Embedding 为可选增强。
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # 既可作为包导入，也可在 scripts/kb_service 目录内直接运行
    from .embedder import (
        Embedder,
        EmbedderError,
        FTSOnlyEmbedder,
        get_embedder,
        provider_name,
    )
    from .reranker import (
        NoOpReranker,
        Reranker,
        get_reranker,
        rerank_provider_name,
    )
except ImportError:  # pragma: no cover
    from embedder import (  # type: ignore
        Embedder,
        EmbedderError,
        FTSOnlyEmbedder,
        get_embedder,
        provider_name,
    )
    from reranker import (  # type: ignore
        NoOpReranker,
        Reranker,
        get_reranker,
        rerank_provider_name,
    )

SCHEMA_VERSION = "kb-service/v1"

_ALNUM_RUN_RE = re.compile(r"[a-z0-9]+")
_CJK_EXTRA_RANGES = (
    (0x3400, 0x4DBF),   # CJK Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0xF900, 0xFAFF),   # CJK Compatibility Ideographs
    (0x20000, 0x2A6DF), # CJK Extension B
)


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    for lo, hi in _CJK_EXTRA_RANGES:
        if lo <= cp <= hi:
            return True
    return False


def tokenize_hybrid(text: str) -> List[str]:
    """中文 bigram + 英文/编号/数字词项的混合归一化分词器。

    入库建索引与查询解析共用本函数，保证 M4A1 / UMP45 / 404 / 格琳 / 莱妮 /
    艾莫号 / 帕拉蒂斯 等词项都能被一致切分。
    """
    if not text:
        return []
    normalized = unicodedata.normalize("NFKC", str(text)).lower()
    tokens: List[str] = []
    n = len(normalized)
    i = 0
    while i < n:
        ch = normalized[i]
        if _is_cjk(ch):
            j = i + 1
            while j < n and _is_cjk(normalized[j]):
                j += 1
            run = normalized[i:j]
            if len(run) == 1:
                tokens.append(run)
            else:
                for k in range(len(run) - 1):
                    tokens.append(run[k : k + 2])
            i = j
            continue
        # ASCII 字母/数字串（NFKC 后全角数字字母已转半角）
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            j = i + 1
            while j < n:
                c = normalized[j]
                if ("a" <= c <= "z") or ("0" <= c <= "9"):
                    j += 1
                else:
                    break
            tokens.append(normalized[i:j])
            i = j
            continue
        # 日文假名 / 西里尔等非 ASCII 字母也按连续段落保留为词项，避免漏检
        if ch.isalpha() or ch.isdigit():
            j = i + 1
            while j < n and (normalized[j].isalnum() and not _is_cjk(normalized[j])):
                j += 1
            piece = normalized[i:j]
            if piece:
                tokens.append(piece)
            i = j
            continue
        i += 1
    return tokens


def build_search_text(text: str) -> str:
    """将文本转换为 FTS5 索引用的空格分隔词项串。"""
    return " ".join(tokenize_hybrid(text))


def build_fts_query(query: str) -> Optional[str]:
    """把用户查询解析为 FTS5 MATCH 表达式（同源分词 + 安全引号）。"""
    tokens = tokenize_hybrid(query or "")
    if not tokens:
        return None
    deduped: List[str] = []
    seen = set()
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            deduped.append(tok)
    # OR 保证高召回，BM25 会自动让同时命中全部词项的文档排名更高。
    return " OR ".join('"' + tok.replace('"', '""') + '"' for tok in deduped)


BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL,
    game TEXT NOT NULL,
    view TEXT NOT NULL,
    category TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    unit_title TEXT NOT NULL,
    section_title TEXT NOT NULL DEFAULT '',
    timeline_order INTEGER NOT NULL DEFAULT 0,
    speakers TEXT NOT NULL DEFAULT '[]',
    speakers_index TEXT NOT NULL DEFAULT '',
    primary_character TEXT,
    lang TEXT NOT NULL DEFAULT 'cn',
    text TEXT NOT NULL,
    char_count INTEGER NOT NULL DEFAULT 0,
    scene_id TEXT,
    source_rel_path TEXT,
    start_line INTEGER,
    end_line INTEGER
);
CREATE INDEX IF NOT EXISTS idx_chunks_game ON chunks(game);
CREATE INDEX IF NOT EXISTS idx_chunks_view ON chunks(view);
CREATE INDEX IF NOT EXISTS idx_chunks_category ON chunks(category);
CREATE INDEX IF NOT EXISTS idx_chunks_primary ON chunks(primary_character);
CREATE INDEX IF NOT EXISTS idx_chunks_timeline ON chunks(timeline_order);
CREATE INDEX IF NOT EXISTS idx_chunks_content_hash ON chunks(content_hash);
CREATE INDEX IF NOT EXISTS idx_chunks_scene_id ON chunks(scene_id);
CREATE TABLE IF NOT EXISTS scenes (
    scene_id TEXT PRIMARY KEY,
    game TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    unit_title TEXT NOT NULL,
    section_index INTEGER NOT NULL DEFAULT 0,
    section_title TEXT NOT NULL DEFAULT '',
    timeline_order INTEGER NOT NULL DEFAULT 0,
    source_rel_path TEXT,
    start_line INTEGER,
    end_line INTEGER,
    text_raw TEXT NOT NULL,
    text_norm TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scenes_unit ON scenes(unit_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    search_text,
    tokenize='unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS kb_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect_db(db_path: str | os.PathLike, readonly: bool = False) -> sqlite3.Connection:
    path = os.fspath(db_path)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    if not readonly:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(BASE_SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO chunks_fts(chunks_fts) VALUES('integrity-check')"
    )
    conn.execute(
        "INSERT INTO kb_meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (SCHEMA_VERSION,),
    )
    conn.commit()


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kb_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    try:
        row = conn.execute("SELECT value FROM kb_meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return row[0] if row else default


def speakers_index(speakers: Sequence[str]) -> str:
    cleaned = []
    for s in speakers or []:
        s = str(s).replace("|", "／").strip()
        if s:
            cleaned.append(s)
    if not cleaned:
        return ""
    return "|" + "|".join(cleaned) + "|"


def _chunk_row_values(chunk: dict) -> tuple:
    speakers = chunk.get("speakers") or []
    if not isinstance(speakers, list):
        speakers = [str(speakers)]
    text = chunk.get("text") or ""
    return (
        str(chunk.get("chunk_id") or ""),
        str(chunk.get("content_hash") or ""),
        str(chunk.get("game") or ""),
        str(chunk.get("view") or ""),
        str(chunk.get("category") or "other"),
        str(chunk.get("unit_id") or ""),
        str(chunk.get("unit_title") or ""),
        str(chunk.get("section_title") or ""),
        int(chunk.get("timeline_order") or 0),
        json.dumps(speakers, ensure_ascii=False),
        speakers_index(speakers),
        chunk.get("primary_character"),
        str(chunk.get("lang") or "cn"),
        text,
        int(chunk.get("char_count") if chunk.get("char_count") is not None else len(text)),
        chunk.get("scene_id"),
        chunk.get("source_rel_path"),
        int(chunk["start_line"]) if chunk.get("start_line") is not None else None,
        int(chunk["end_line"]) if chunk.get("end_line") is not None else None,
    )


# ---------------------------------------------------------------------------
# sqlite-vec 可选支持
# ---------------------------------------------------------------------------

def load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """尝试加载 sqlite-vec 扩展。未安装时返回 False（不抛异常）。"""
    try:
        import sqlite_vec  # type: ignore
    except Exception:
        return False
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return True
    except Exception:
        return False


def sqlite_vec_available() -> bool:
    try:
        import sqlite_vec  # noqa: F401  # type: ignore
        return True
    except Exception:
        return False


def vec_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='chunks_vec'"
    ).fetchone()
    return row is not None


def create_vec_table(conn: sqlite3.Connection, dim: int) -> None:
    if dim <= 0:
        raise ValueError("向量维度必须为正整数")
    if not load_sqlite_vec(conn):
        raise RuntimeError(
            "检测到向量建库需求，但未安装 sqlite-vec。请先执行：pip install sqlite-vec"
        )
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0(embedding float[{int(dim)}])"
    )
    set_meta(conn, "vector_dim", str(int(dim)))
    set_meta(conn, "vector_enabled", "1")


def vec_row_exists(conn: sqlite3.Connection, rowid: int) -> bool:
    if not vec_table_exists(conn):
        return False
    try:
        row = conn.execute(
            "SELECT rowid FROM chunks_vec WHERE rowid = ?", (rowid,)
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def delete_vec_row(conn: sqlite3.Connection, rowid: int) -> None:
    if not vec_table_exists(conn):
        return
    try:
        conn.execute("DELETE FROM chunks_vec WHERE rowid = ?", (rowid,))
    except sqlite3.Error:
        pass


def insert_vec_row(conn: sqlite3.Connection, rowid: int, embedding: Sequence[float]) -> None:
    try:
        from sqlite_vec import serialize_float32  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("sqlite-vec 未安装，无法写入向量") from exc
    blob = serialize_float32([float(x) for x in embedding])
    conn.execute(
        "INSERT INTO chunks_vec(rowid, embedding) VALUES (?, ?)", (rowid, blob)
    )


# ---------------------------------------------------------------------------
# 检索引擎
# ---------------------------------------------------------------------------

def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(x) for x in value if x is not None and str(x) != ""]
    return [str(value)] if str(value) != "" else []


class KBEngine:
    """单个 SQLite 知识库文件的查询接口。"""

    def __init__(
        self,
        db_path: str | os.PathLike,
        embedder: Optional[Embedder] = None,
        reranker: Optional[Reranker] = None,
        auto_load_vec: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        if not self.db_path.exists():
            raise FileNotFoundError(f"知识库文件不存在: {self.db_path}")
        self._vec_loaded = False
        self.conn = connect_db(self.db_path, readonly=True)
        if auto_load_vec:
            self._vec_loaded = load_sqlite_vec(self.conn)
        if embedder is None:
            prov = provider_name()
            if prov in ("fts_only", "fts", "none", ""):
                embedder = FTSOnlyEmbedder()
            else:
                try:
                    embedder = get_embedder(prov)
                except Exception as exc:
                    print(f"[kb] Embedder 初始化失败，降级为 fts_only: {exc}", file=sys.stderr)
                    embedder = FTSOnlyEmbedder()
        self.embedder = embedder
        if reranker is None:
            rprov = rerank_provider_name()
            if rprov in ("none", "noop", "off", "false", ""):
                reranker = NoOpReranker()
            else:
                try:
                    reranker = get_reranker(rprov)
                except Exception as exc:
                    print(f"[kb] Reranker 初始化失败，降级为 none: {exc}", file=sys.stderr)
                    reranker = NoOpReranker()
        self.reranker = reranker
        self.game = get_meta(self.conn, "game")

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def __enter__(self) -> "KBEngine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ---- 元信息 ----
    def has_vectors(self) -> bool:
        try:
            if not vec_table_exists(self.conn):
                return False
            row = self.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()
            return bool(row and row[0] > 0)
        except sqlite3.Error:
            return False

    def vector_count(self) -> int:
        try:
            if not vec_table_exists(self.conn):
                return 0
            row = self.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    def health(self) -> Dict[str, Any]:
        total = int(self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        views = {
            row[0]: int(row[1])
            for row in self.conn.execute(
                "SELECT view, COUNT(*) FROM chunks GROUP BY view ORDER BY view"
            )
        }
        categories = {
            row[0]: int(row[1])
            for row in self.conn.execute(
                "SELECT category, COUNT(*) FROM chunks GROUP BY category ORDER BY category"
            )
        }
        tl = self.conn.execute(
            "SELECT MIN(timeline_order), MAX(timeline_order) FROM chunks"
        ).fetchone()
        vec_exists = vec_table_exists(self.conn)
        vec_count = self.vector_count()
        return {
            "db_path": str(self.db_path),
            "db_size_bytes": self.db_path.stat().st_size,
            "game": self.game or get_meta(self.conn, "game", "unknown"),
            "schema_version": get_meta(self.conn, "schema_version", SCHEMA_VERSION),
            "chunk_count": total,
            "views": views,
            "categories": categories,
            "timeline_min": int(tl[0]) if tl and tl[0] is not None else None,
            "timeline_max": int(tl[1]) if tl and tl[1] is not None else None,
            "has_vectors": bool(vec_exists and vec_count > 0),
            "vector_table_exists": bool(vec_exists),
            "vector_count": vec_count,
            "embed_provider": getattr(self.embedder, "provider", "unknown"),
            "embed_model": get_meta(self.conn, "embed_model"),
            "rerank_provider": getattr(self.reranker, "provider", "none"),
            "rerank_model": getattr(self.reranker, "model_name", None),
        }

    # ---- SQL 过滤 ----
    def _build_filters(
        self,
        *,
        game: Optional[str] = None,
        view: Any = None,
        category: Any = None,
        speakers: Any = None,
        primary_character: Optional[str] = None,
        max_timeline_order: Optional[int] = None,
        lang: Optional[str] = None,
        min_timeline_order: Optional[int] = None,
        table_alias: str = "c",
    ) -> Tuple[List[str], List[Any]]:
        where: List[str] = []
        params: List[Any] = []
        p = f"{table_alias}."
        if game:
            where.append(f"{p}game = ?")
            params.append(str(game))
        views = _as_list(view)
        if views:
            placeholders = ",".join("?" for _ in views)
            where.append(f"{p}view IN ({placeholders})")
            params.extend(views)
        cats = _as_list(category)
        if cats:
            placeholders = ",".join("?" for _ in cats)
            where.append(f"{p}category IN ({placeholders})")
            params.extend(cats)
        for spk in _as_list(speakers):
            where.append(f"instr({p}speakers_index, ?) > 0")
            params.append(f"|{str(spk).replace('|', '／').strip()}|")
        if primary_character is not None and str(primary_character) != "":
            where.append(f"{p}primary_character = ?")
            params.append(str(primary_character))
        if max_timeline_order is not None:
            where.append(f"{p}timeline_order <= ?")
            params.append(int(max_timeline_order))
        if min_timeline_order is not None:
            where.append(f"{p}timeline_order >= ?")
            params.append(int(min_timeline_order))
        if lang:
            where.append(f"{p}lang = ?")
            params.append(str(lang))
        return where, params

    def _row_to_dict(
        self, row: sqlite3.Row, score: float, matched_by: str
    ) -> Dict[str, Any]:
        try:
            speakers = json.loads(row["speakers"])
            if not isinstance(speakers, list):
                speakers = []
        except Exception:
            speakers = []
        return {
            "chunk_id": row["chunk_id"],
            "content_hash": row["content_hash"],
            "game": row["game"],
            "view": row["view"],
            "category": row["category"],
            "unit_id": row["unit_id"],
            "unit_title": row["unit_title"],
            "section_title": row["section_title"],
            "timeline_order": int(row["timeline_order"]),
            "speakers": speakers,
            "primary_character": row["primary_character"],
            "lang": row["lang"],
            "text": row["text"],
            "char_count": int(row["char_count"]),
            "scene_id": row["scene_id"] if "scene_id" in row.keys() else None,
            "source_rel_path": row["source_rel_path"] if "source_rel_path" in row.keys() else None,
            "start_line": int(row["start_line"]) if "start_line" in row.keys() and row["start_line"] is not None else None,
            "end_line": int(row["end_line"]) if "end_line" in row.keys() and row["end_line"] is not None else None,
            "score": float(score),
            "matched_by": matched_by,
        }

    def get_scene_text(self, scene_id: str, fmt: str = "norm") -> Optional[Dict[str, Any]]:
        """按 scene_id 直接从单文件 SQLite 中取回完整小节原文与来源行号。"""
        row = self.conn.execute(
            "SELECT * FROM scenes WHERE scene_id = ?", (str(scene_id).strip(),)
        ).fetchone()
        if not row:
            return None
        res: Dict[str, Any] = {
            "scene_id": row["scene_id"],
            "game": row["game"],
            "unit_id": row["unit_id"],
            "unit_title": row["unit_title"],
            "section_index": int(row["section_index"]),
            "section_title": row["section_title"],
            "timeline_order": int(row["timeline_order"]),
            "source_rel_path": row["source_rel_path"],
            "start_line": int(row["start_line"]) if row["start_line"] is not None else None,
            "end_line": int(row["end_line"]) if row["end_line"] is not None else None,
        }
        if fmt == "raw":
            res["text"] = row["text_raw"]
        elif fmt == "both":
            res["text_raw"] = row["text_raw"]
            res["text_norm"] = row["text_norm"]
        else:
            res["text"] = row["text_norm"]
        return res

    # ---- FTS 检索 ----
    def _fts_search(
        self,
        query: str,
        filters: Dict[str, Any],
        limit: int,
    ) -> List[Tuple[int, sqlite3.Row, float]]:
        fts_query = build_fts_query(query)
        if not fts_query:
            return []
        where, params = self._build_filters(**filters)
        sql = (
            "SELECT c.*, bm25(chunks_fts) AS bm25_score "
            "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
            "WHERE chunks_fts MATCH ?"
        )
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " ORDER BY bm25_score ASC, c.timeline_order ASC, c.id ASC LIMIT ?"
        params = [fts_query] + params + [int(limit)]
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        # bm25() 越小越相关，转为越大越相关的正分展示
        return [
            (int(r["id"]), r, -float(r["bm25_score"])) for r in rows
        ]

    def _filter_listing(
        self,
        filters: Dict[str, Any],
        limit: int,
        order: str = "ASC",
    ) -> List[Tuple[int, sqlite3.Row, float]]:
        where, params = self._build_filters(**filters)
        sql = "SELECT c.* FROM chunks c"
        if where:
            sql += " WHERE " + " AND ".join(where)
        direction = "DESC" if order.upper() == "DESC" else "ASC"
        sql += (
            f" ORDER BY c.timeline_order {direction}, c.id {direction} LIMIT ?"
        )
        params = params + [int(limit)]
        rows = self.conn.execute(sql, params).fetchall()
        return [(int(r["id"]), r, 0.0) for r in rows]

    # ---- 向量检索 ----
    def _vector_rank(
        self,
        query: str,
        filters: Dict[str, Any],
        candidate_k: int,
    ) -> List[Tuple[int, sqlite3.Row, float]]:
        if not self.has_vectors():
            return []
        if isinstance(self.embedder, FTSOnlyEmbedder) or getattr(
            self.embedder, "provider", "fts_only"
        ) in ("fts_only", "fts", "none", ""):
            return []
        db_embed_model = get_meta(self.conn, "embed_model")
        cur_embed_model = getattr(self.embedder, "model_name", None) or getattr(
            self.embedder, "model", None
        )
        if db_embed_model and cur_embed_model and db_embed_model != cur_embed_model:
            print(
                f"[kb] 向量模型不匹配（库={db_embed_model}, 当前={cur_embed_model}），跳过向量检索",
                file=sys.stderr,
            )
            return []
        if not self._vec_loaded:
            self._vec_loaded = load_sqlite_vec(self.conn)
            if not self._vec_loaded:
                return []
        try:
            qvec = self.embedder.embed_query(query)
        except Exception as exc:
            print(f"[kb] 查询向量化失败，仅使用 FTS: {exc}", file=sys.stderr)
            return []
        try:
            from sqlite_vec import serialize_float32  # type: ignore
        except Exception:
            return []
        blob = serialize_float32([float(x) for x in qvec])
        # 放宽候选池以抵消结构化过滤带来的损失
        fetch_k = max(candidate_k * 5, 100)
        try:
            vec_rows = self.conn.execute(
                "SELECT rowid, distance FROM chunks_vec "
                "WHERE embedding MATCH ? AND k = ?",
                (blob, int(fetch_k)),
            ).fetchall()
        except sqlite3.Error as exc:
            print(f"[kb] sqlite-vec 检索失败，仅使用 FTS: {exc}", file=sys.stderr)
            return []
        if not vec_rows:
            return []
        dist_map: Dict[int, float] = {
            int(r["rowid"]): float(r["distance"]) for r in vec_rows
        }
        ids = list(dist_map.keys())
        where, params = self._build_filters(**filters)
        placeholders = ",".join("?" for _ in ids)
        sql = f"SELECT c.* FROM chunks c WHERE c.id IN ({placeholders})"
        if where:
            sql += " AND " + " AND ".join(where)
        params = ids + params
        rows = self.conn.execute(sql, params).fetchall()
        # 按向量距离升序（越小越近）排序并截断
        rows.sort(key=lambda r: dist_map.get(int(r["id"]), 1e9))
        result: List[Tuple[int, sqlite3.Row, float]] = []
        for r in rows[:candidate_k]:
            dist = dist_map.get(int(r["id"]), 0.0)
            result.append((int(r["id"]), r, 1.0 / (1.0 + max(dist, 0.0))))
        return result

    # ---- 对外检索接口 ----
    def search(
        self,
        query: str = "",
        *,
        game: Optional[str] = None,
        view: Any = None,
        category: Any = None,
        speakers: Any = None,
        primary_character: Optional[str] = None,
        max_timeline_order: Optional[int] = None,
        lang: Optional[str] = None,
        min_timeline_order: Optional[int] = None,
        top_k: int = 8,
        use_vectors: Optional[bool] = None,
        use_rerank: Optional[bool] = None,
        rerank_pool: int = 32,
        rrf_k: int = 60,
    ) -> List[Dict[str, Any]]:
        top_k = max(1, min(int(top_k or 8), 200))
        filters: Dict[str, Any] = {
            "game": game,
            "view": view,
            "category": category,
            "speakers": speakers,
            "primary_character": primary_character,
            "max_timeline_order": max_timeline_order,
            "lang": lang,
            "min_timeline_order": min_timeline_order,
        }
        query = (query or "").strip()
        if not query:
            rows = self._filter_listing(filters, top_k, order="ASC")
            return [
                self._row_to_dict(r, 0.0, "filter") for _, r, _ in rows
            ]

        has_reranker = (
            self.reranker is not None
            and not isinstance(self.reranker, NoOpReranker)
            and getattr(self.reranker, "provider", "none") not in ("none", "noop", "off", "")
        )
        want_rerank = (use_rerank if use_rerank is not None else has_reranker) and has_reranker
        pool_size = max(top_k * 4, int(rerank_pool or 32)) if want_rerank else top_k

        has_vec = self.has_vectors()
        want_vec = (use_vectors if use_vectors is not None else has_vec) and has_vec
        candidate_k = max(pool_size * 2, 50)
        fts_hits = self._fts_search(query, filters, candidate_k)
        vec_hits: List[Tuple[int, sqlite3.Row, float]] = []
        if want_vec:
            vec_hits = self._vector_rank(query, filters, candidate_k)

        if not vec_hits:
            # fts_only 或向量不可用：直接按 BM25 排名。
            stage1_results = [
                self._row_to_dict(row, bm25_pos, "fts5_bm25")
                for _id, row, bm25_pos in fts_hits[:pool_size]
            ]
        else:
            # RRF 融合 FTS5 BM25 排名与向量排名
            fused: Dict[int, Dict[str, Any]] = {}
            for rank, (rid, row, score) in enumerate(fts_hits, start=1):
                item = fused.setdefault(
                    rid,
                    {
                        "row": row,
                        "fts_rank": None,
                        "vec_rank": None,
                        "fts_score": score,
                        "vec_score": 0.0,
                    },
                )
                item["fts_rank"] = rank
            for rank, (rid, row, score) in enumerate(vec_hits, start=1):
                item = fused.setdefault(
                    rid,
                    {
                        "row": row,
                        "fts_rank": None,
                        "vec_rank": None,
                        "fts_score": 0.0,
                        "vec_score": 0.0,
                    },
                )
                item["vec_rank"] = rank
                item["vec_score"] = score
            ranked: List[Tuple[float, Dict[str, Any]]] = []
            for item in fused.values():
                score = 0.0
                matched = []
                if item["fts_rank"] is not None:
                    score += 1.0 / (rrf_k + item["fts_rank"])
                    matched.append("fts")
                if item["vec_rank"] is not None:
                    score += 1.0 / (rrf_k + item["vec_rank"])
                    matched.append("vec")
                item["rrf_score"] = score
                item["matched_by"] = "+".join(matched) + "_rrf"
                ranked.append((score, item))
            ranked.sort(
                key=lambda x: (-x[0], x[1]["row"]["timeline_order"], x[1]["row"]["id"])
            )
            stage1_results = [
                self._row_to_dict(item["row"], score, item["matched_by"])
                for score, item in ranked[:pool_size]
            ]

        if want_rerank and len(stage1_results) > 1:
            try:
                return self.reranker.rerank(query, stage1_results, top_k=top_k)
            except Exception as exc:
                print(f"[kb] 重排失败，回退粗排结果: {exc}", file=sys.stderr)
        return stage1_results[:top_k]

    def search_character_memory(
        self,
        character: str,
        query: str = "",
        *,
        top_k: int = 8,
        game: Optional[str] = None,
        max_timeline_order: Optional[int] = None,
        use_rerank: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        return self.search(
            query,
            game=game,
            view="character_memory",
            primary_character=character,
            max_timeline_order=max_timeline_order,
            top_k=top_k,
            use_rerank=use_rerank,
        )

    def search_character_style(
        self,
        character: str,
        query: str = "",
        *,
        top_k: int = 8,
        game: Optional[str] = None,
        max_timeline_order: Optional[int] = None,
        use_rerank: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        return self.search(
            query,
            game=game,
            view="character_style",
            primary_character=character,
            max_timeline_order=max_timeline_order,
            top_k=top_k,
            use_rerank=use_rerank,
        )


def open_engine(db_path: str | os.PathLike, **kwargs) -> KBEngine:
    return KBEngine(db_path, **kwargs)
