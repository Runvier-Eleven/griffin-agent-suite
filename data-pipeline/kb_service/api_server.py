#!/usr/bin/env python3
"""FastAPI HTTP REST 服务（可选依赖 fastapi + uvicorn）。

未安装可选依赖时给出清晰安装提示：
  pip install fastapi uvicorn
启动：
  KB_DB_GFL1=data/kb_export/gfl1_kb.db KB_DB_GFL2=data/kb_export/gfl2_kb.db \
    python3 scripts/kb_service/api_server.py --host 127.0.0.1 --port 8765
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))
WORKSPACE = THIS_DIR.parent.parent

from db import KBEngine  # noqa: E402


def _default_db_path(game: str) -> Path:
    env_key = f"KB_DB_{game.upper()}"
    if os.environ.get(env_key):
        return Path(os.environ[env_key])
    return WORKSPACE / "data" / "kb_export" / f"{game}_kb.db"


def _search_engines(
    engines: Dict[str, KBEngine],
    *,
    game: Optional[str],
    query: str,
    view: Any = None,
    category: Any = None,
    speakers: Any = None,
    primary_character: Optional[str] = None,
    max_timeline_order: Optional[int] = None,
    lang: Optional[str] = None,
    top_k: int = 8,
    use_rerank: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    if game:
        selected = [game]
    else:
        selected = list(engines.keys())
    merged: List[Dict[str, Any]] = []
    for g in selected:
        engine = engines.get(g)
        if engine is None:
            continue
        hits = engine.search(
            query,
            view=view,
            category=category,
            speakers=speakers,
            primary_character=primary_character,
            max_timeline_order=max_timeline_order,
            lang=lang,
            top_k=top_k,
            use_rerank=use_rerank,
        )
        merged.extend(hits)
    if query.strip():
        merged.sort(key=lambda x: (-float(x.get("score", 0.0)), int(x.get("timeline_order", 0))))
    else:
        merged.sort(key=lambda x: (int(x.get("timeline_order", 0)), x.get("game", "")))
    return merged[: max(1, min(int(top_k or 8), 200))]


def create_app():
    try:
        from fastapi import FastAPI, HTTPException
        from pydantic import BaseModel
    except ImportError as exc:
        raise RuntimeError(
            "api_server.py 需要可选依赖 fastapi 与 uvicorn。"
            "请先执行：pip install fastapi uvicorn"
        ) from exc

    app = FastAPI(
        title="GFL Embedded Hybrid Knowledge Base API",
        version="1.0.0",
        description="少女前线 GFL1/GFL2 单文件 SQLite FTS5(+可选向量) 检索服务",
    )

    engines: Dict[str, KBEngine] = {}
    for game in ("gfl1", "gfl2"):
        db_path = _default_db_path(game)
        if db_path.exists():
            engines[game] = KBEngine(db_path)
    app.state.engines = engines

    class SearchRequest(BaseModel):
        query: str = ""
        game: Optional[str] = None
        view: Optional[str] = None
        category: Optional[str] = None
        speakers: Optional[Union[str, List[str]]] = None
        primary_character: Optional[str] = None
        max_timeline_order: Optional[int] = None
        lang: Optional[str] = "cn"
        top_k: int = 8
        use_rerank: Optional[bool] = None

    class CharacterRequest(BaseModel):
        character: Optional[str] = None
        primary_character: Optional[str] = None
        query: str = ""
        game: Optional[str] = None
        max_timeline_order: Optional[int] = None
        top_k: int = 8
        use_rerank: Optional[bool] = None

    def _payload(model: Any) -> Dict[str, Any]:
        if hasattr(model, "model_dump"):
            return model.model_dump()
        return model.dict()

    def _check_game(game: Optional[str]) -> None:
        if game and game not in ("gfl1", "gfl2"):
            raise HTTPException(status_code=400, detail=f"不支持的作品: {game}")

    @app.get("/")
    def root():
        return {
            "service": "gfl-kb-api",
            "mounted_games": sorted(engines.keys()),
            "endpoints": [
                "GET /v1/health",
                "POST /v1/search",
                "POST /v1/character/memory",
                "POST /v1/character/style",
                "GET /v1/scene/{scene_id}",
            ],
        }

    @app.get("/v1/health")
    def health():
        infos = {}
        total_chunks = 0
        any_vectors = False
        for game, engine in engines.items():
            h = engine.health()
            infos[game] = h
            total_chunks += int(h.get("chunk_count", 0))
            any_vectors = any_vectors or bool(h.get("has_vectors"))
        return {
            "status": "ok" if engines else "empty",
            "mounted_databases": infos,
            "mounted_games": sorted(engines.keys()),
            "total_chunks": total_chunks,
            "has_vectors": any_vectors,
        }

    @app.post("/v1/search")
    def search(req: SearchRequest):
        data = _payload(req)
        game = data.get("game")
        _check_game(game)
        if game and game not in engines:
            raise HTTPException(status_code=404, detail=f"知识库未挂载: {game}")
        hits = _search_engines(
            engines,
            game=game,
            query=data.get("query") or "",
            view=data.get("view"),
            category=data.get("category"),
            speakers=data.get("speakers"),
            primary_character=data.get("primary_character"),
            max_timeline_order=data.get("max_timeline_order"),
            lang=data.get("lang"),
            top_k=data.get("top_k") or 8,
            use_rerank=data.get("use_rerank"),
        )
        return {"query": data.get("query") or "", "count": len(hits), "results": hits}

    @app.post("/v1/character/memory")
    def character_memory(req: CharacterRequest):
        data = _payload(req)
        character = data.get("character") or data.get("primary_character")
        if not character:
            raise HTTPException(status_code=400, detail="必须提供 character（角色中文规范名）")
        game = data.get("game")
        _check_game(game)
        if game and game not in engines:
            raise HTTPException(status_code=404, detail=f"知识库未挂载: {game}")
        hits = _search_engines(
            engines,
            game=game,
            query=data.get("query") or "",
            view="character_memory",
            primary_character=character,
            max_timeline_order=data.get("max_timeline_order"),
            top_k=data.get("top_k") or 8,
            use_rerank=data.get("use_rerank"),
        )
        return {
            "character": character,
            "view": "character_memory",
            "count": len(hits),
            "results": hits,
        }

    @app.post("/v1/character/style")
    def character_style(req: CharacterRequest):
        data = _payload(req)
        character = data.get("character") or data.get("primary_character")
        if not character:
            raise HTTPException(status_code=400, detail="必须提供 character（角色中文规范名）")
        game = data.get("game")
        _check_game(game)
        if game and game not in engines:
            raise HTTPException(status_code=404, detail=f"知识库未挂载: {game}")
        hits = _search_engines(
            engines,
            game=game,
            query=data.get("query") or "",
            view="character_style",
            primary_character=character,
            max_timeline_order=data.get("max_timeline_order"),
            top_k=data.get("top_k") or 8,
            use_rerank=data.get("use_rerank"),
        )
        return {
            "character": character,
            "view": "character_style",
            "count": len(hits),
            "results": hits,
        }

    @app.get("/v1/scene/{scene_id:path}")
    def get_scene(scene_id: str, game: Optional[str] = None, fmt: str = "norm"):
        if not game and ":" in scene_id:
            prefix = scene_id.split(":", 1)[0]
            if prefix in ("gfl1", "gfl2"):
                game = prefix
        _check_game(game)
        targets = [game] if game else sorted(engines.keys())
        for g in targets:
            engine = engines.get(g)
            if not engine:
                continue
            scene = engine.get_scene_text(scene_id, fmt=fmt)
            if scene is not None:
                return scene
        raise HTTPException(status_code=404, detail=f"未找到小节原文: {scene_id}")

    return app


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="启动 GFL 知识库 FastAPI 服务")
    parser.add_argument("--host", default=os.environ.get("KB_API_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KB_API_PORT", "8765")))
    args = parser.parse_args(argv)
    try:
        import uvicorn  # type: ignore
    except ImportError:
        print(
            "[error] 缺少可选依赖 uvicorn。请执行：pip install fastapi uvicorn",
            file=sys.stderr,
        )
        return 2
    try:
        app = create_app()
    except RuntimeError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    if not app.state.engines:
        print(
            "[warn] 未找到任何知识库文件，请先运行 ingest.py 或设置 KB_DB_GFL1 / KB_DB_GFL2",
            file=sys.stderr,
        )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
