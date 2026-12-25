#!/usr/bin/env python3
"""Runtime capability probing for the modular GFL plugin suite.

Follows Antigravity plugin precedence:
1. Optional test/env overrides: GFL_DISABLED_PLUGINS / GFL_ENABLED_PLUGINS (comma-separated).
2. User config (~/.gemini/config/config.json -> plugins.<dir_name>.enabled) wins whenever present.
3. Fallback to plugin manifest (~/.gemini/config/plugins/<dir_name>/plugin.json -> not disabled).
4. If the plugin directory does not exist, returns False.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Optional

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")
)
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"
DEFAULT_PLUGINS_DIR = DEFAULT_CONFIG_DIR / "plugins"

GFL_PLUGINS = (
    "gfl-voice",
    "gfl-griffin-home",
    "gfl-kb",
    "gfl-griffin-economy",
    "gfl-gchat",
    "gfl-fact",
    "gfl-griffin-integrity",
    "gfl-griffin-facilities",
)


def _env_set(var_name: str) -> set[str]:
    raw = os.environ.get(var_name, "").strip()
    if not raw:
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _read_json(path: Path) -> Dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _find_manifest(plugins_dir: Path, plugin_name: str) -> Optional[Path]:
    for cand in (
        plugins_dir / plugin_name / "plugin.json",
        plugins_dir / "core" / plugin_name / "plugin.json",
        plugins_dir / "optional" / plugin_name / "plugin.json",
    ):
        if cand.is_file():
            return cand
    return None


def is_plugin_enabled(
    plugin_name: str,
    *,
    config_path: Optional[Path] = None,
    plugins_dir: Optional[Path] = None,
) -> bool:
    disabled_override = _env_set("GFL_DISABLED_PLUGINS")
    if plugin_name in disabled_override:
        return False
    enabled_override = _env_set("GFL_ENABLED_PLUGINS")
    if plugin_name in enabled_override:
        return True

    p_dir = Path(plugins_dir or os.environ.get("GFL_PLUGINS_DIR") or DEFAULT_PLUGINS_DIR)
    manifest_path = _find_manifest(p_dir, plugin_name)
    if manifest_path is None:
        return False

    c_path = Path(config_path or os.environ.get("AGY_CONFIG_PATH") or DEFAULT_CONFIG_PATH)
    cfg = _read_json(c_path)
    plugins_cfg = cfg.get("plugins")
    if isinstance(plugins_cfg, dict):
        entry = plugins_cfg.get(plugin_name)
        if isinstance(entry, dict) and "enabled" in entry:
            return bool(entry["enabled"])

    manifest = _read_json(manifest_path)
    return not bool(manifest.get("disabled", False))


def active_capabilities(
    *,
    config_path: Optional[Path] = None,
    plugins_dir: Optional[Path] = None,
) -> Dict[str, bool]:
    kw = {"config_path": config_path, "plugins_dir": plugins_dir}
    return {
        "voice": is_plugin_enabled("gfl-voice", **kw),
        "kb": is_plugin_enabled("gfl-kb", **kw),
        "griffin_home": is_plugin_enabled("gfl-griffin-home", **kw),
        "economy": is_plugin_enabled("gfl-griffin-economy", **kw),
        "gchat": is_plugin_enabled("gfl-gchat", **kw),
        "fact": is_plugin_enabled("gfl-fact", **kw),
        "integrity": is_plugin_enabled("gfl-griffin-integrity", **kw),
        "facilities": is_plugin_enabled("gfl-griffin-facilities", **kw),
    }
