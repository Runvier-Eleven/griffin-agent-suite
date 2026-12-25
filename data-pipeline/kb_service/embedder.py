#!/usr/bin/env python3
"""可插拔 Embedding 通道（仅标准库实现默认 fts_only）。

环境变量：
  EMBED_PROVIDER = fts_only（默认） | openai_compat | local
  EMBED_BASE_URL   openai_compat 的 OpenAI 兼容服务地址，如 http://127.0.0.1:8000/v1
  EMBED_API_KEY    openai_compat 的 API Key（本地服务可留空）
  EMBED_MODEL      模型名（openai_compat 默认 text-embedding-3-small；
                   local 默认 BAAI/bge-m3）
  EMBED_TIMEOUT    openai_compat 请求超时秒数，默认 60
  EMBED_BATCH_SIZE 可选：单次 embedding 批量大小，默认 32
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import urllib.error
import urllib.request
from typing import List, Optional, Sequence


class EmbedderError(RuntimeError):
    pass


class Embedder:
    provider = "base"

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> List[float]:
        return self.embed_texts([text])[0]


class FTSOnlyEmbedder(Embedder):
    provider = "fts_only"

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        raise EmbedderError(
            "当前 EMBED_PROVIDER=fts_only，不执行向量嵌入。"
            "如需向量索引，请设置 EMBED_PROVIDER=openai_compat 或 local 后重新运行 "
            "ingest.py --with-embeddings。"
        )


class OpenAICompatEmbedder(Embedder):
    provider = "openai_compat"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        batch_size: Optional[int] = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("EMBED_BASE_URL") or "").strip()
        self.api_key = (api_key if api_key is not None else os.environ.get("EMBED_API_KEY", "")).strip()
        self.model = (
            model or os.environ.get("EMBED_MODEL") or "text-embedding-3-small"
        ).strip()
        self.timeout = float(
            timeout
            if timeout is not None
            else os.environ.get("EMBED_TIMEOUT") or 60
        )
        self.batch_size = int(
            batch_size
            if batch_size is not None
            else os.environ.get("EMBED_BATCH_SIZE") or 32
        )
        if not self.base_url:
            raise EmbedderError(
                "EMBED_PROVIDER=openai_compat 需要设置 EMBED_BASE_URL，"
                "例如 http://127.0.0.1:8000/v1。"
            )
        if not self.model:
            raise EmbedderError("EMBED_PROVIDER=openai_compat 需要设置 EMBED_MODEL。")

    def _endpoint(self) -> str:
        url = self.base_url.rstrip("/")
        if url.endswith("/embeddings"):
            return url
        return url + "/embeddings"

    def _post_batch(self, texts: Sequence[str]) -> List[List[float]]:
        payload = {"model": self.model, "input": list(texts)}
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
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            raise EmbedderError(
                f"Embedding 请求失败 HTTP {exc.code}: {body}"
            ) from exc
        except Exception as exc:
            raise EmbedderError(
                f"无法连接 Embedding 服务 {self._endpoint()}: {exc}"
            ) from exc
        try:
            obj = json.loads(raw)
            items = obj["data"]
            items = sorted(items, key=lambda x: x.get("index", 0))
            vectors = [item["embedding"] for item in items]
        except Exception as exc:
            raise EmbedderError(
                f"Embedding 响应格式异常（需要 OpenAI /embeddings 兼容格式）: {raw[:300]}"
            ) from exc
        if len(vectors) != len(texts):
            raise EmbedderError(
                f"Embedding 返回数量不匹配：请求 {len(texts)} 条，返回 {len(vectors)} 条"
            )
        return [[float(x) for x in vec] for vec in vectors]

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        result: List[List[float]] = []
        bs = max(1, self.batch_size)
        for i in range(0, len(texts), bs):
            result.extend(self._post_batch(texts[i : i + bs]))
        return result


class LocalSentenceTransformerEmbedder(Embedder):
    provider = "local"

    def __init__(
        self,
        model: Optional[str] = None,
        device: Optional[str] = None,
        fp16: Optional[bool] = None,
        max_length: Optional[int] = None,
        batch_size: Optional[int] = None,
    ) -> None:
        self.model_name = (
            model or os.environ.get("EMBED_MODEL") or "BAAI/bge-base-zh-v1.5"
        ).strip()
        self.device_pref = (
            device or os.environ.get("EMBED_DEVICE") or "auto"
        ).strip().lower()
        if fp16 is None:
            env_fp16 = (os.environ.get("EMBED_FP16") or "1").strip().lower()
            self.fp16 = env_fp16 not in ("0", "false", "no", "off")
        else:
            self.fp16 = bool(fp16)
        self.max_length = max(
            64,
            int(
                max_length
                if max_length is not None
                else os.environ.get("EMBED_MAX_LENGTH") or 512
            ),
        )
        self.batch_size = max(
            1,
            int(
                batch_size
                if batch_size is not None
                else os.environ.get("EMBED_BATCH_SIZE") or 64
            ),
        )
        self._model = None
        self._device = None

    def _load(self):
        if self._model is not None:
            return self._model
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        os.environ.setdefault("TQDM_DISABLE", "1")
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import torch  # type: ignore
                from sentence_transformers import SentenceTransformer  # type: ignore
            except ImportError as exc:
                raise EmbedderError(
                    "EMBED_PROVIDER=local 需要可选依赖 sentence-transformers。"
                    "请先执行：pip install sentence-transformers torch"
                ) from exc
            if self.device_pref == "auto":
                device = "cuda" if torch.cuda.is_available() else "cpu"
            else:
                device = self.device_pref
            use_fp16 = bool(self.fp16 and device.startswith("cuda"))
            try:
                if use_fp16:
                    try:
                        model = SentenceTransformer(
                            self.model_name,
                            device=device,
                            model_kwargs={"torch_dtype": torch.float16},
                        )
                    except TypeError:
                        model = SentenceTransformer(self.model_name, device=device)
                        try:
                            model.half()
                        except Exception:
                            pass
                else:
                    model = SentenceTransformer(self.model_name, device=device)
                model.max_seq_length = self.max_length
                self._model = model
                self._device = device
            except Exception as exc:
                if device.startswith("cuda"):
                    print(
                        f"[kb] Embedding CUDA 加载失败，回退 CPU: {exc}",
                        file=sys.stderr,
                    )
                    try:
                        model = SentenceTransformer(self.model_name, device="cpu")
                        model.max_seq_length = self.max_length
                        self._model = model
                        self._device = "cpu"
                    except Exception as cpu_exc:
                        raise EmbedderError(
                            f"加载本地 Embedding 模型失败（{self.model_name}）：{cpu_exc}"
                        ) from cpu_exc
                else:
                    raise EmbedderError(
                        f"加载本地 Embedding 模型失败（{self.model_name}）：{exc}"
                    ) from exc
        return self._model

    def embed_query(self, text: str) -> List[float]:
        q = str(text or "")
        low = self.model_name.lower()
        if "bge-" in low and "-zh-" in low and q:
            q = "为这个句子生成表示以用于检索相关文章：" + q
        return self.embed_texts([q])[0]

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        model = self._load()
        with contextlib.redirect_stdout(sys.stderr):
            vectors = model.encode(
                list(texts),
                batch_size=self.batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        return [[float(x) for x in vec] for vec in vectors]


def get_embedder(provider: Optional[str] = None) -> Embedder:
    """按环境变量创建 Embedder。"""
    p = (provider or os.environ.get("EMBED_PROVIDER") or "fts_only").strip().lower()
    if p in ("fts_only", "fts", "none", ""):
        return FTSOnlyEmbedder()
    if p in ("openai_compat", "openai", "api"):
        return OpenAICompatEmbedder()
    if p in ("local", "sentence_transformers", "sentence-transformers"):
        return LocalSentenceTransformerEmbedder()
    raise EmbedderError(
        f"未知 EMBED_PROVIDER={p!r}。可选值：fts_only / openai_compat / local"
    )


def provider_name() -> str:
    return (os.environ.get("EMBED_PROVIDER") or "fts_only").strip().lower()
