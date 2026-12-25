#!/usr/bin/env python3
"""MCP server entry for gfl-kb (7 KB search tools + set_gpu_kb_mode)."""

from __future__ import annotations

import gc
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("TQDM_DISABLE", "1")

STATE_PATH = Path(
    os.environ.get("GFL_VOICE_STATE")
    or (
        Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
        / "plugins"
        / "gfl-voice"
        / "state.json"
    )
)
def _resolve_kb_service_dir() -> Path:
    env_dir = os.environ.get("GFL_KB_SERVICE_DIR")
    if env_dir:
        return Path(env_dir)
    resolved = Path(__file__).resolve()
    for idx in (3, 4):
        if len(resolved.parents) > idx:
            cand = resolved.parents[idx] / "data-pipeline" / "kb_service"
            if cand.is_dir():
                return cand
    return Path.home() / "griffin_workspace" / "rp" / "assets" / "knowledge_base" / "kb_service"


KB_SERVICE_DIR = _resolve_kb_service_dir()


def _resolve_core_dir() -> Path:
    env_dir = os.environ.get("GFL_CORE_DIR")
    if env_dir:
        return Path(env_dir)
    resolved = Path(__file__).resolve()
    for idx in (3, 4):
        if len(resolved.parents) > idx:
            cand = resolved.parents[idx] / "gfl_core"
            if cand.is_dir():
                return cand
    return Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")) / "gfl_core"


CORE_DIR = _resolve_core_dir()
for p in (CORE_DIR, KB_SERVICE_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mcp_server as base_mcp  # noqa: E402
from db import KBEngine  # noqa: E402
from embedder import FTSOnlyEmbedder, LocalSentenceTransformerEmbedder  # noqa: E402
from reranker import LocalCrossEncoderReranker, NoOpReranker  # noqa: E402
from state_store import load_state, update_state  # noqa: E402

base_mcp.SERVER_INFO = {"name": "gfl-kb", "version": "1.0.0"}

_CURRENT_GPU_MODE: Optional[bool] = None
_SHARED_EMBEDDER = None
_SHARED_RERANKER = None


def _release_gpu_models() -> bool:
    global _SHARED_EMBEDDER, _SHARED_RERANKER
    released = False
    for obj in (_SHARED_EMBEDDER, _SHARED_RERANKER):
        if obj is not None and getattr(obj, "_model", None) is not None:
            try:
                del obj._model
            except Exception:
                pass
            obj._model = None
            released = True
    _SHARED_EMBEDDER = None
    _SHARED_RERANKER = None

    for eng in list(base_mcp._ENGINES.values()):
        try:
            eng.embedder = FTSOnlyEmbedder()
            eng.reranker = NoOpReranker()
        except Exception:
            pass

    if released:
        gc.collect()
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass
    return released


def _sync_gpu_mode(force_mode: Optional[bool] = None) -> bool:
    global _CURRENT_GPU_MODE, _SHARED_EMBEDDER, _SHARED_RERANKER
    st = load_state(STATE_PATH)
    want_gpu = bool(st.get("gpu_kb_mode", False)) if force_mode is None else bool(force_mode)

    if _CURRENT_GPU_MODE is want_gpu:
        return want_gpu

    if want_gpu:
        os.environ["EMBED_PROVIDER"] = "local"
        os.environ["RERANK_PROVIDER"] = "local"
        if _SHARED_EMBEDDER is None:
            _SHARED_EMBEDDER = LocalSentenceTransformerEmbedder(
                model=os.environ.get("EMBED_MODEL", "BAAI/bge-base-zh-v1.5"),
                fp16=True,
            )
        if _SHARED_RERANKER is None:
            _SHARED_RERANKER = LocalCrossEncoderReranker(
                model=os.environ.get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3"),
                fp16=True,
            )
        for eng in list(base_mcp._ENGINES.values()):
            eng.embedder = _SHARED_EMBEDDER
            eng.reranker = _SHARED_RERANKER
    else:
        os.environ["EMBED_PROVIDER"] = "fts_only"
        os.environ["RERANK_PROVIDER"] = "none"
        _release_gpu_models()

    _CURRENT_GPU_MODE = want_gpu
    return want_gpu


def _patched_get_engine(game: str) -> Optional[KBEngine]:
    if game in base_mcp._ENGINES:
        return base_mcp._ENGINES[game]
    path = base_mcp._db_path(game)
    if not path.exists():
        return None
    want_gpu = _sync_gpu_mode()
    if want_gpu:
        eng = KBEngine(path, embedder=_SHARED_EMBEDDER, reranker=_SHARED_RERANKER)
    else:
        eng = KBEngine(path, embedder=FTSOnlyEmbedder(), reranker=NoOpReranker())
    base_mcp._ENGINES[game] = eng
    return eng


base_mcp.get_engine = _patched_get_engine
_ORIG_CALL_TOOL = base_mcp.call_tool


def _wrapped_call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    args = arguments or {}
    if name == "set_gpu_kb_mode":
        enabled = args.get("enabled")
        if enabled is not None:
            update_state({"gpu_kb_mode": bool(enabled)}, STATE_PATH)
            active = _sync_gpu_mode(force_mode=bool(enabled))
        else:
            active = _sync_gpu_mode()
        return {
            "gpu_kb_mode": active,
            "mode_label": "GPU 向量+重排全开（RTX 3050 FP16）" if active else "零显存轻量模式（FTS5 + 世界书 + 角色卡）",
            "embed_model": os.environ.get("EMBED_MODEL", "BAAI/bge-base-zh-v1.5") if active else None,
            "rerank_model": os.environ.get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3") if active else None,
            "state_path": str(STATE_PATH),
        }

    active = _sync_gpu_mode()
    res = _ORIG_CALL_TOOL(name, args)
    if isinstance(res, dict):
        res.setdefault("gpu_kb_mode", active)
    return res


base_mcp.call_tool = _wrapped_call_tool
base_mcp.TOOLS = list(base_mcp.TOOLS) + [
    {
        "name": "set_gpu_kb_mode",
        "description": (
            "查看或热切换 gfl-kb 的显存知识库开关（gpu_kb_mode）。"
            "开启时启用 GFL1 向量 + bge-reranker-v2-m3 重排，全面调用知识库、台词库与世界书；"
            "关闭时立即卸载 GPU 模型并释放显存，回退为零显存 FTS5 模式。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {
                    "type": "boolean",
                    "description": "true 开启显存模式；false 关闭并释放显存；省略则仅查询当前状态",
                }
            },
        },
    }
]

if __name__ == "__main__":
    os.environ["EMBED_PROVIDER"] = "fts_only"
    os.environ["RERANK_PROVIDER"] = "none"
    sys.exit(base_mcp.serve_stdio())
