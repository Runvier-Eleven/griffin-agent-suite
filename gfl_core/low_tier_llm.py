#!/usr/bin/env python3
"""Low-tier LLM adapter for Griffin background clerical & summary tasks.

Supports:
1. `opencode_cli` backend: invokes local `opencode run --archived --format json -m <free_model>`
   for zero-cost local/free clerical summarization.
2. `openai_compatible` backend: pure stdlib `urllib.request` POST to `/chat/completions`,
   reading the API key strictly from `os.environ[api_key_env]` (never hardcoded).
3. Deterministic template fallback: whenever disabled, unreachable, missing binary/key,
   or returning invalid/empty output, silently falls back to `fallback_text` without raising.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from state_store import load_state  # noqa: E402

DEFAULT_OPENCODE_MODEL = "opencode/deepseek-v4.1-flash-free"


def _resolve_low_tier_config(
    state_path: Optional[Path] = None,
    config_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if config_override is not None:
        return dict(config_override)
    st = load_state(state_path)
    tiers = st.get("model_tiers")
    if isinstance(tiers, dict) and isinstance(tiers.get("low_tier_api"), dict):
        return dict(tiers["low_tier_api"])
    return {"enabled": False, "provider": "openai_compatible"}


def _call_opencode_cli(
    prompt: str,
    *,
    system: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    cli_bin = str(cfg.get("cli_path") or "").strip()
    if not cli_bin or not Path(cli_bin).is_file():
        cli_bin = shutil.which("opencode") or ""
    if not cli_bin:
        return {"ok": False, "reason": "OPENCODE_CLI_NOT_FOUND"}

    model = str(cfg.get("model") or DEFAULT_OPENCODE_MODEL).strip()
    timeout_sec = max(5, int(cfg.get("timeout_sec", 25)))
    full_prompt = f"{system.strip()}\n\n{prompt.strip()}" if system.strip() else prompt.strip()

    cmd = [
        cli_bin,
        "run",
        "--archived",
        "--format",
        "json",
        "-m",
        model,
        full_prompt,
    ]
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "OPENCODE_TIMEOUT", "model": model}
    except Exception as exc:
        return {"ok": False, "reason": f"OPENCODE_EXEC_ERROR: {exc}", "model": model}

    latency_ms = int((time.monotonic() - t0) * 1000)
    if proc.returncode != 0:
        return {
            "ok": False,
            "reason": f"OPENCODE_NONZERO_RC_{proc.returncode}",
            "stderr": (proc.stderr or "")[:300],
            "model": model,
            "latency_ms": latency_ms,
        }

    chunks: List[str] = []
    usage: Dict[str, Any] = {}
    for line in (proc.stdout or "").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "text":
            part = ev.get("part") or {}
            txt = part.get("text")
            if isinstance(txt, str) and txt:
                chunks.append(txt)
        elif ev.get("type") == "step_finish":
            part = ev.get("part") or {}
            if isinstance(part.get("tokens"), dict):
                usage = part["tokens"]
            if "cost" in part:
                usage["cost"] = part["cost"]

    text = "".join(chunks).strip()
    if not text:
        return {"ok": False, "reason": "OPENCODE_EMPTY_OUTPUT", "model": model, "latency_ms": latency_ms}

    return {
        "ok": True,
        "backend": "opencode_cli",
        "model": model,
        "latency_ms": latency_ms,
        "usage": usage,
        "text": text,
    }


def _call_openai_compatible(
    prompt: str,
    *,
    system: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    model = str(cfg.get("model") or "").strip()
    api_key_env = str(cfg.get("api_key_env") or "GFL_LOW_TIER_API_KEY").strip()
    api_key = os.environ.get(api_key_env, "").strip()
    timeout_sec = max(5, int(cfg.get("timeout_sec", 20)))

    if not base_url or not model:
        return {"ok": False, "reason": "OPENAI_COMPAT_INCOMPLETE_CONFIG"}
    if not api_key and not cfg.get("allow_empty_key", False):
        return {"ok": False, "reason": f"MISSING_ENV_KEY:{api_key_env}"}

    messages: List[Dict[str, str]] = []
    if system.strip():
        messages.append({"role": "system", "content": system.strip()})
    messages.append({"role": "user", "content": prompt.strip()})

    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": float(cfg.get("temperature", 0.2)),
            "max_tokens": int(cfg.get("max_tokens", 512)),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        return {"ok": False, "reason": f"HTTP_ERROR:{exc}", "model": model}
    except Exception as exc:
        return {"ok": False, "reason": f"REQUEST_ERROR:{exc}", "model": model}

    latency_ms = int((time.monotonic() - t0) * 1000)
    try:
        data = json.loads(raw)
        choices = data.get("choices") or []
        text = str(choices[0]["message"]["content"]).strip() if choices else ""
    except Exception as exc:
        return {"ok": False, "reason": f"INVALID_RESPONSE_JSON:{exc}", "model": model, "latency_ms": latency_ms}

    if not text:
        return {"ok": False, "reason": "EMPTY_COMPLETION", "model": model, "latency_ms": latency_ms}

    return {
        "ok": True,
        "backend": "openai_compatible",
        "model": model,
        "latency_ms": latency_ms,
        "usage": data.get("usage", {}),
        "text": text,
    }


def generate_low_tier_text(
    prompt: str,
    *,
    system: str = "你是格里芬后勤文书助手。只输出简洁、客观、无角色扮演色彩的中文事实文本。",
    fallback_text: str = "",
    state_path: Optional[Path] = None,
    config_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate low-tier clerical text with guaranteed deterministic fallback."""
    cfg = _resolve_low_tier_config(state_path=state_path, config_override=config_override)
    if not cfg.get("enabled", False):
        return {
            "ok": True,
            "backend": "deterministic_fallback",
            "fallback_reason": "LOW_TIER_API_DISABLED",
            "text": fallback_text or prompt[:240],
        }

    provider = str(cfg.get("provider") or "openai_compatible").strip().lower()
    if provider == "opencode_cli":
        res = _call_opencode_cli(prompt, system=system, cfg=cfg)
    elif provider == "openai_compatible":
        res = _call_openai_compatible(prompt, system=system, cfg=cfg)
    else:
        res = {"ok": False, "reason": f"UNSUPPORTED_PROVIDER:{provider}"}

    if res.get("ok"):
        return res

    return {
        "ok": True,
        "backend": "deterministic_fallback",
        "fallback_reason": res.get("reason", "UNKNOWN_ERROR"),
        "detail": res,
        "text": fallback_text or prompt[:240],
    }


def summarize_clerical_record(
    title: str,
    facts: List[str],
    *,
    state_path: Optional[Path] = None,
    config_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compress a list of objective facts into a 1-3 sentence clerical log summary."""
    clean_facts = [str(f).strip() for f in facts if str(f).strip()]
    fallback = f"【{title}】" + ("；".join(clean_facts[:6]) if clean_facts else "无变更记录。")
    prompt = (
        f"请将以下格里芬后勤客观事实压缩为 1-2 句简洁的中文归档摘要（严禁虚构、严禁角色扮演）：\n"
        f"标题：{title}\n"
        + "\n".join(f"- {f}" for f in clean_facts[:20])
    )
    return generate_low_tier_text(
        prompt,
        fallback_text=fallback,
        state_path=state_path,
        config_override=config_override,
    )
