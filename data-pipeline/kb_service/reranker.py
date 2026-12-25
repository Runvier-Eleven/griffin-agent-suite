#!/usr/bin/env python3
"""可插拔重排（Reranker）通道（默认 none，仅标准库即可运行）。

环境变量：
  RERANK_PROVIDER   = none（默认） | local | openai_compat
  RERANK_MODEL      模型名（local 默认 BAAI/bge-reranker-v2-m3）
  RERANK_DEVICE     auto（默认） | cuda | cpu
  RERANK_FP16       1（默认，CUDA 下启用 FP16） | 0
  RERANK_BATCH_SIZE 批大小，默认 16
  RERANK_MAX_LENGTH 最大输入长度，默认 512
  RERANK_BASE_URL   openai_compat 的重排服务地址，如 http://127.0.0.1:8000/v1
  RERANK_API_KEY    openai_compat 的 API Key（本地服务可留空）
  RERANK_TIMEOUT    openai_compat 请求超时秒数，默认 60
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence


class RerankerError(RuntimeError):
    pass


def _sigmoid(x: float) -> float:
    x = max(-50.0, min(50.0, float(x)))
    return 1.0 / (1.0 + math.exp(-x))


def _ensure_quiet_hf_env() -> None:
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("TQDM_DISABLE", "1")


class Reranker:
    provider = "base"
    model_name: Optional[str] = None

    def rerank(
        self, query: str, items: List[Dict[str, Any]], top_k: int
    ) -> List[Dict[str, Any]]:
        raise NotImplementedError


class NoOpReranker(Reranker):
    provider = "none"
    model_name = None

    def rerank(
        self, query: str, items: List[Dict[str, Any]], top_k: int
    ) -> List[Dict[str, Any]]:
        return items[:top_k]


class LocalCrossEncoderReranker(Reranker):
    provider = "local"

    def __init__(
        self,
        model: Optional[str] = None,
        device: Optional[str] = None,
        fp16: Optional[bool] = None,
        batch_size: Optional[int] = None,
        max_length: Optional[int] = None,
    ) -> None:
        self.model_name = (
            model or os.environ.get("RERANK_MODEL") or "BAAI/bge-reranker-v2-m3"
        ).strip()
        self.device_pref = (
            device or os.environ.get("RERANK_DEVICE") or "auto"
        ).strip().lower()
        if fp16 is None:
            env_fp16 = (os.environ.get("RERANK_FP16") or "1").strip().lower()
            self.fp16 = env_fp16 not in ("0", "false", "no", "off")
        else:
            self.fp16 = bool(fp16)
        self.batch_size = max(
            1,
            int(
                batch_size
                if batch_size is not None
                else os.environ.get("RERANK_BATCH_SIZE") or 16
            ),
        )
        self.max_length = max(
            64,
            int(
                max_length
                if max_length is not None
                else os.environ.get("RERANK_MAX_LENGTH") or 512
            ),
        )
        self._model = None
        self._device = None

    def _resolve_device(self, torch_mod) -> str:
        if self.device_pref in ("cpu", "cuda"):
            return self.device_pref
        if self.device_pref == "auto":
            return "cuda" if torch_mod.cuda.is_available() else "cpu"
        return self.device_pref

    def _build_model(self, CrossEncoder, torch_mod, device: str):
        use_fp16 = bool(self.fp16 and device.startswith("cuda"))
        kwargs: Dict[str, Any] = {
            "max_length": self.max_length,
            "device": device,
        }
        if use_fp16:
            # sentence-transformers 不同版本参数名可能为 model_kwargs 或 automodel_args
            try:
                return CrossEncoder(
                    self.model_name,
                    model_kwargs={"torch_dtype": torch_mod.float16},
                    **kwargs,
                )
            except TypeError:
                try:
                    return CrossEncoder(
                        self.model_name,
                        automodel_args={"torch_dtype": torch_mod.float16},
                        **kwargs,
                    )
                except TypeError:
                    model = CrossEncoder(self.model_name, **kwargs)
                    try:
                        model.model.half()
                    except Exception:
                        pass
                    return model
        return CrossEncoder(self.model_name, **kwargs)

    def _load(self):
        if self._model is not None:
            return self._model
        _ensure_quiet_hf_env()
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import torch  # type: ignore
                from sentence_transformers import CrossEncoder  # type: ignore
            except ImportError as exc:
                raise RerankerError(
                    "RERANK_PROVIDER=local 需要可选依赖 sentence-transformers 与 torch。"
                ) from exc
            device = self._resolve_device(torch)
            try:
                self._model = self._build_model(CrossEncoder, torch, device)
                self._device = device
            except Exception as exc:
                if device.startswith("cuda"):
                    print(
                        f"[kb] CrossEncoder CUDA 加载失败，回退 CPU: {exc}",
                        file=sys.stderr,
                    )
                    try:
                        self._model = self._build_model(CrossEncoder, torch, "cpu")
                        self._device = "cpu"
                    except Exception as cpu_exc:
                        raise RerankerError(
                            f"加载本地重排模型失败（{self.model_name}）：{cpu_exc}"
                        ) from cpu_exc
                else:
                    raise RerankerError(
                        f"加载本地重排模型失败（{self.model_name}）：{exc}"
                    ) from exc
        return self._model

    def rerank(
        self, query: str, items: List[Dict[str, Any]], top_k: int
    ) -> List[Dict[str, Any]]:
        if not items or not (query or "").strip():
            return items[:top_k]
        model = self._load()
        pairs = [(query, str(it.get("text") or "")) for it in items]
        with contextlib.redirect_stdout(sys.stderr):
            try:
                raw_scores = model.predict(
                    pairs,
                    batch_size=self.batch_size,
                    show_progress_bar=False,
                )
            except Exception as exc:
                if self._device and str(self._device).startswith("cuda"):
                    print(
                        f"[kb] CrossEncoder CUDA 推理异常，回退 CPU: {exc}",
                        file=sys.stderr,
                    )
                    import torch  # type: ignore
                    from sentence_transformers import CrossEncoder  # type: ignore

                    self._model = self._build_model(CrossEncoder, torch, "cpu")
                    self._device = "cpu"
                    raw_scores = self._model.predict(
                        pairs,
                        batch_size=max(1, min(self.batch_size, 8)),
                        show_progress_bar=False,
                    )
                else:
                    raise RerankerError(f"重排推理失败: {exc}") from exc

        rescored: List[Dict[str, Any]] = []
        for it, raw in zip(items, raw_scores):
            norm_score = _sigmoid(float(raw))
            copy_item = dict(it)
            copy_item["rerank_score"] = norm_score
            copy_item["score"] = norm_score
            mb = str(copy_item.get("matched_by") or "")
            if "+rerank" not in mb:
                copy_item["matched_by"] = f"{mb}+rerank" if mb else "rerank"
            rescored.append(copy_item)

        rescored.sort(
            key=lambda x: (
                -float(x.get("rerank_score", 0.0)),
                int(x.get("timeline_order", 0)),
            )
        )
        return rescored[:top_k]


class OpenAICompatReranker(Reranker):
    provider = "openai_compat"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("RERANK_BASE_URL") or ""
        ).strip()
        self.api_key = (
            api_key
            if api_key is not None
            else os.environ.get("RERANK_API_KEY", "")
        ).strip()
        self.model_name = (
            model or os.environ.get("RERANK_MODEL") or "BAAI/bge-reranker-v2-m3"
        ).strip()
        self.timeout = float(
            timeout
            if timeout is not None
            else os.environ.get("RERANK_TIMEOUT") or 60
        )
        if not self.base_url:
            raise RerankerError(
                "RERANK_PROVIDER=openai_compat 需要设置 RERANK_BASE_URL"
            )

    def _endpoint(self) -> str:
        url = self.base_url.rstrip("/")
        if url.endswith("/rerank"):
            return url
        return url + "/rerank"

    def rerank(
        self, query: str, items: List[Dict[str, Any]], top_k: int
    ) -> List[Dict[str, Any]]:
        if not items or not (query or "").strip():
            return items[:top_k]
        payload = {
            "model": self.model_name,
            "query": query,
            "documents": [str(it.get("text") or "") for it in items],
            "top_n": min(top_k, len(items)),
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self._endpoint(), data=data, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
            obj = json.loads(raw)
            rows = obj.get("results") or []
        except Exception as exc:
            raise RerankerError(f"远程 Rerank 请求失败: {exc}") from exc

        rescored: List[Dict[str, Any]] = []
        for r in rows:
            idx = int(r.get("index", -1))
            if not (0 <= idx < len(items)):
                continue
            sc = float(r.get("relevance_score", r.get("score", 0.0)))
            copy_item = dict(items[idx])
            copy_item["rerank_score"] = sc
            copy_item["score"] = sc
            mb = str(copy_item.get("matched_by") or "")
            if "+rerank" not in mb:
                copy_item["matched_by"] = f"{mb}+rerank" if mb else "rerank"
            rescored.append(copy_item)

        rescored.sort(key=lambda x: -float(x.get("rerank_score", 0.0)))
        return rescored[:top_k]


def rerank_provider_name() -> str:
    return (os.environ.get("RERANK_PROVIDER") or "none").strip().lower()


def get_reranker(provider: Optional[str] = None) -> Reranker:
    p = (provider or rerank_provider_name()).strip().lower()
    if p in ("none", "noop", "off", "false", ""):
        return NoOpReranker()
    if p in ("local", "cross_encoder", "cross-encoder", "sentence_transformers"):
        return LocalCrossEncoderReranker()
    if p in ("openai_compat", "openai", "api", "http"):
        return OpenAICompatReranker()
    raise RerankerError(
        f"未知 RERANK_PROVIDER={p!r}。可选值：none / local / openai_compat"
    )
