#!/usr/bin/env python3
"""Atomic state.json store for gfl-voice and companion plugins."""

from __future__ import annotations

import copy
import json
import os
import secrets
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")
)
DEFAULT_STATE_PATH = Path(
    os.environ.get(
        "GFL_VOICE_STATE",
        str(DEFAULT_CONFIG_DIR / "plugins" / "gfl-voice" / "state.json"),
    )
)
DEFAULT_GRIFFIN_ROOT = Path(
    os.environ.get("GFL_GRIFFIN_ROOT") or (Path.home() / "griffin_workspace" / "griffin")
)
DEFAULT_RP_ROOT = Path(
    os.environ.get("GFL_RP_ROOT") or (Path.home() / "griffin_workspace" / "rp")
)
DEFAULT_ASSETS_ROOT = Path(
    os.environ.get("GFL_ASSETS_ROOT") or (DEFAULT_RP_ROOT / "assets")
)

DEFAULT_STATE: Dict[str, Any] = {
    "active_character": "UMP45",
    "intensity": "medium",
    "chat_mode": False,
    "session_chat_modes": {},
    "gchat_subagent_model": "Gemini Neon (Low)",
    "active_gchats": {},
    "fact_subagent_model": "Gemini Neon (Low)",
    "fact_default_rounds": 3,
    "fact_max_rounds": 8,
    "active_facts": {},
    "watchdog_action": "quarantine",
    "watchdog_quarantine_days": 7,
    "watchdog_idle_seconds": 600,
    "task_subagent_model": "inherit",
    "subagent_model": "Gemini Neon (Low)",
    "model_tiers": {
        "mind_chat": "inherit",
        "mind_subagent": "Gemini Neon (Low)",
        "low_tier_subagent": "flash_lite",
        "low_tier_api": {
            "enabled": False,
            "provider": "openai_compatible",
            "cli_path": "",
            "base_url": "",
            "model": "",
            "api_key_env": "GFL_LOW_TIER_API_KEY",
            "timeout_sec": 25,
        },
    },
    "gpu_kb_mode": False,
    "griffin_root": str(DEFAULT_GRIFFIN_ROOT),
    "griffin_max_gb": 5,
    "skip_trivial": False,
    "muted": False,
    "anti_repetition": True,
    "context_isolation": True,
    "assets_root": str(DEFAULT_ASSETS_ROOT),
    "quotes_dir": str(DEFAULT_ASSETS_ROOT / "quotes"),
    "memory_dir": str(DEFAULT_RP_ROOT / "mem"),
    "card_index": {},
}


def resolve_state_path(state_path: Optional[Path] = None) -> Path:
    if state_path is not None:
        return Path(state_path)
    cfg_dir = Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
    return Path(
        os.environ.get(
            "GFL_VOICE_STATE",
            str(cfg_dir / "plugins" / "gfl-voice" / "state.json"),
        )
    )


def load_state(state_path: Optional[Path] = None) -> Dict[str, Any]:
    path = resolve_state_path(state_path)
    merged: Dict[str, Any] = copy.deepcopy(DEFAULT_STATE)
    try:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged.update(raw)
    except Exception:
        pass
    return merged


def save_state(data: Dict[str, Any], state_path: Optional[Path] = None) -> Path:
    path = resolve_state_path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    return path


def update_state(updates: Dict[str, Any], state_path: Optional[Path] = None) -> Dict[str, Any]:
    st = load_state(state_path)
    st.update(updates)
    save_state(st, state_path)
    return st
