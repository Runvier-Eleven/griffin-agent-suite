#!/usr/bin/env python3
"""Cross-platform one-click installer for Griffin Agent Suite.

Pure Python 3 standard library.
- Dynamically discovers core plugins under plugins/core/* and optional plugins under plugins/optional/*.
- Provides an interactive 2-level menu (Main Menu + Optional Plugins Submenu) as well as
  --non-interactive CLI mode.
- Installs plugins into a flat Antigravity-compatible layout (<agy-config-dir>/plugins/<plugin_name>).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parent
PLUGINS_ROOT = REPO_ROOT / "plugins"
RENDER_EXTS: Set[str] = {".md", ".json", ".tmpl", ".txt"}


@dataclass(frozen=True)
class PluginInfo:
    name: str
    dir_name: str
    tier: str  # "core" | "optional"
    path: Path
    display_name: str
    version: str
    description: str
    default_enabled: bool
    aliases: Tuple[str, ...]


def _derive_aliases(dir_name: str, manifest_name: str) -> Tuple[str, ...]:
    """Derive short CLI aliases automatically without any hardcoded MODULE_MAP."""
    candidates: List[str] = []
    for raw in (dir_name, manifest_name):
        token = raw.strip().lower()
        if not token:
            continue
        if token not in candidates:
            candidates.append(token)
        if token.startswith("gfl-griffin-"):
            short = token[len("gfl-griffin-") :]
            if short and short not in candidates:
                candidates.append(short)
            mid = token[len("gfl-") :]
            if mid and mid not in candidates:
                candidates.append(mid)
        elif token.startswith("gfl-"):
            short = token[len("gfl-") :]
            if short and short not in candidates:
                candidates.append(short)
    return tuple(candidates)


def _scan_tier(tier_dir: Path, tier: str) -> List[PluginInfo]:
    if not tier_dir.is_dir():
        return []
    discovered: List[PluginInfo] = []
    for child in sorted(tier_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name.startswith(".") or child.name == "__pycache__":
            continue
        manifest_path = child / "plugin.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                manifest = {}
        except Exception:
            manifest = {}

        name = str(manifest.get("name") or child.name).strip()
        display_name = str(manifest.get("displayName") or name).strip()
        version = str(manifest.get("version") or "0.0.0").strip()
        description = str(manifest.get("description") or "").strip()
        default_enabled = not bool(manifest.get("disabled", False))
        aliases = _derive_aliases(child.name, name)
        discovered.append(
            PluginInfo(
                name=name,
                dir_name=child.name,
                tier=tier,
                path=child,
                display_name=display_name,
                version=version,
                description=description,
                default_enabled=default_enabled,
                aliases=aliases,
            )
        )
    # Put default-enabled plugins first, then alphabetical by dir_name
    discovered.sort(key=lambda p: (not p.default_enabled, p.dir_name))
    return discovered


def discover_plugins(plugins_root: Optional[Path] = None) -> Tuple[List[PluginInfo], List[PluginInfo]]:
    """Dynamically scan plugins/core/* and plugins/optional/*."""
    root = plugins_root or PLUGINS_ROOT
    core_plugins = _scan_tier(root / "core", "core")
    optional_plugins = _scan_tier(root / "optional", "optional")
    return core_plugins, optional_plugins


def _build_alias_index(plugins: Sequence[PluginInfo]) -> Dict[str, PluginInfo]:
    index: Dict[str, PluginInfo] = {}
    # Register canonical dir_name / name first so they always win
    for p in plugins:
        index[p.dir_name.lower()] = p
        index[p.name.lower()] = p
    for p in plugins:
        for alias in p.aliases:
            index.setdefault(alias.lower(), p)
    return index


def _parse_modules(
    raw: str,
    core_plugins: Sequence[PluginInfo],
    optional_plugins: Sequence[PluginInfo],
) -> List[PluginInfo]:
    all_plugins = list(core_plugins) + list(optional_plugins)
    tokens = [t.strip().lower() for t in raw.split(",") if t.strip()]
    if not tokens or "all" in tokens:
        return all_plugins
    if tokens == ["core"]:
        return list(core_plugins)

    alias_index = _build_alias_index(all_plugins)
    selected: List[PluginInfo] = []
    seen: Set[str] = set()
    for t in tokens:
        if t == "core":
            for cp in core_plugins:
                if cp.dir_name not in seen:
                    seen.add(cp.dir_name)
                    selected.append(cp)
            continue
        if t == "optional":
            for op in optional_plugins:
                if op.dir_name not in seen:
                    seen.add(op.dir_name)
                    selected.append(op)
            continue
        matched = alias_index.get(t)
        if matched is None:
            valid = ", ".join(p.aliases[-1] if p.aliases else p.dir_name for p in all_plugins)
            raise ValueError(
                f"Unknown module '{t}'. Valid choices: {valid}, full plugin names, 'core', or 'all'."
            )
        if matched.dir_name not in seen:
            seen.add(matched.dir_name)
            selected.append(matched)
    return selected


def _prompt(label: str, default: str = "") -> str:
    prompt_str = f"{label} [{default}]: " if default else f"{label}: "
    try:
        ans = input(prompt_str).strip()
    except EOFError:
        return default
    return ans or default


def _render_text(text: str, placeholders: Dict[str, str]) -> str:
    for key, val in placeholders.items():
        text = text.replace(key, val)
    return text


def _copy_and_render_plugin(
    src_plugin: Path,
    dst_plugin: Path,
    placeholders: Dict[str, str],
) -> None:
    preserve_files: Dict[str, bytes] = {}
    for keep_name in ("state.json",):
        kp = dst_plugin / keep_name
        if kp.is_file():
            preserve_files[keep_name] = kp.read_bytes()

    dst_plugin.mkdir(parents=True, exist_ok=True)

    for root, dirs, files in os.walk(src_plugin):
        rel = Path(root).relative_to(src_plugin)
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".griffin_keys")]
        target_dir = dst_plugin / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in files:
            if fname in ("state.json", "keys.json") or fname.endswith(".pyc"):
                continue
            sp = Path(root) / fname
            if fname.endswith(".tmpl"):
                out_name = fname[: -len(".tmpl")]
                tp = target_dir / out_name
                content = _render_text(sp.read_text(encoding="utf-8"), placeholders)
                tp.write_text(content, encoding="utf-8")
            elif fname == "state.example.json":
                # Keep rendered example and materialize state.json only if absent
                content = _render_text(sp.read_text(encoding="utf-8"), placeholders)
                (target_dir / fname).write_text(content, encoding="utf-8")
                state_target = target_dir / "state.json"
                if not state_target.exists() and "state.json" not in preserve_files:
                    state_target.write_text(content, encoding="utf-8")
            elif sp.suffix.lower() in RENDER_EXTS:
                content = _render_text(sp.read_text(encoding="utf-8"), placeholders)
                (target_dir / fname).write_text(content, encoding="utf-8")
            else:
                shutil.copy2(sp, target_dir / fname)

    for keep_name, raw_bytes in preserve_files.items():
        (dst_plugin / keep_name).write_bytes(raw_bytes)


def _copy_gfl_core(src_core: Path, dst_core: Path) -> None:
    dst_core.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src_core):
        rel = Path(root).relative_to(src_core)
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        target_dir = dst_core / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in files:
            if fname.endswith(".pyc"):
                continue
            shutil.copy2(Path(root) / fname, target_dir / fname)


def _seed_example_assets(rp_root: Path) -> bool:
    assets_dir = rp_root / "assets"
    chars_dir = assets_dir / "characters"
    quotes_dir = assets_dir / "quotes"
    mem_dir = rp_root / "mem"
    assets_dir.mkdir(parents=True, exist_ok=True)
    mem_dir.mkdir(parents=True, exist_ok=True)

    is_empty = not any(assets_dir.iterdir())
    if not is_empty:
        return False

    chars_dir.mkdir(parents=True, exist_ok=True)
    quotes_dir.mkdir(parents=True, exist_ok=True)
    ex_card = REPO_ROOT / "examples" / "example_doll.json"
    ex_quotes = REPO_ROOT / "examples" / "example_quotes.txt"
    if ex_card.is_file():
        shutil.copy2(ex_card, chars_dir / "DEMO-01.json")
    if ex_quotes.is_file():
        shutil.copy2(ex_quotes, quotes_dir / "DEMO-01.txt")
    return True


def _update_agy_config(agy_config_dir: Path, installed_plugins: Sequence[PluginInfo]) -> None:
    cfg_path = agy_config_dir / "config.json"
    cfg: Dict = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}
    plugins_cfg = cfg.setdefault("plugins", {})
    if isinstance(plugins_cfg, dict):
        for p in installed_plugins:
            entry = plugins_cfg.get(p.dir_name)
            if not isinstance(entry, dict):
                plugins_cfg[p.dir_name] = {"enabled": True}
            else:
                entry.setdefault("enabled", True)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _perform_install(
    selected_plugins: Sequence[PluginInfo],
    *,
    agy_config_dir: str,
    griffin_root: str,
    rp_root: str,
    python_bin: str,
    kb_python_bin: str,
) -> int:
    agy_dir = Path(agy_config_dir).expanduser().resolve()
    grf_dir = Path(griffin_root).expanduser().resolve()
    rp_dir = Path(rp_root).expanduser().resolve()
    py_bin = str(Path(python_bin).expanduser())
    kb_py_bin = str(Path(kb_python_bin or python_bin).expanduser())

    placeholders = {
        "{{PYTHON_BIN}}": py_bin.replace("\\", "/"),
        "{{KB_PYTHON_BIN}}": kb_py_bin.replace("\\", "/"),
        "{{AGY_CONFIG_DIR}}": str(agy_dir).replace("\\", "/"),
        "{{GRIFFIN_ROOT}}": str(grf_dir).replace("\\", "/"),
        "{{RP_ROOT}}": str(rp_dir).replace("\\", "/"),
    }

    print(f"[Install] Copying gfl_core -> {agy_dir / 'gfl_core'}")
    _copy_gfl_core(REPO_ROOT / "gfl_core", agy_dir / "gfl_core")

    plugins_dst = agy_dir / "plugins"
    for p in selected_plugins:
        if not p.path.is_dir():
            print(f"  ! Warning: plugin source not found: {p.path}", file=sys.stderr)
            continue
        dst_p = plugins_dst / p.dir_name
        print(f"[Install] Rendering [{p.tier}] {p.dir_name} -> {dst_p}")
        _copy_and_render_plugin(p.path, dst_p, placeholders)

    grf_dir.mkdir(parents=True, exist_ok=True)
    seeded = _seed_example_assets(rp_dir)
    if seeded:
        print(f"[Install] Seeded starter example doll (DEMO-01) into {rp_dir / 'assets'}")
    else:
        print(f"[Install] Existing assets found in {rp_dir / 'assets'} (left untouched)")

    _update_agy_config(agy_dir, selected_plugins)
    print(f"[Install] Updated {agy_dir / 'config.json'}")
    print("[Install] Done! Installed modules:", ", ".join(p.dir_name for p in selected_plugins))
    return 0


def _uninstall(agy_config_dir: Path, selected_plugins: Sequence[PluginInfo]) -> int:
    print(f"[Uninstall] Target config dir: {agy_config_dir}")
    plugins_root = agy_config_dir / "plugins"
    for p in selected_plugins:
        pdir = plugins_root / p.dir_name
        if not pdir.is_dir():
            continue
        # Preserve state.json and .griffin_keys if present
        has_state = (pdir / "state.json").is_file()
        has_keys = (pdir / ".griffin_keys").is_dir()
        if has_state or has_keys:
            for item in list(pdir.iterdir()):
                if item.name in ("state.json", ".griffin_keys"):
                    continue
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            print(f"  - Cleaned {p.dir_name} (preserved user state.json / .griffin_keys)")
        else:
            shutil.rmtree(pdir)
            print(f"  - Removed {p.dir_name}")

    core_dir = agy_config_dir / "gfl_core"
    if core_dir.is_dir():
        shutil.rmtree(core_dir)
        print("  - Removed gfl_core")

    print("[Uninstall] Complete.")
    return 0


def _prompt_paths(
    agy_config_dir: str,
    griffin_root: str,
    rp_root: str,
    python_bin: str,
    kb_python_bin: str,
    include_kb: bool,
) -> Tuple[str, str, str, str, str]:
    print("\n--- 配置安装路径（直接回车使用默认值）---")
    agy_config_dir = _prompt("Antigravity config dir", agy_config_dir)
    griffin_root = _prompt("Griffin Home root dir", griffin_root)
    rp_root = _prompt("RP assets/memory root dir", rp_root)
    python_bin = _prompt("Python executable", python_bin)
    if include_kb:
        kb_python_bin = _prompt("KB Python executable (for gfl-kb)", kb_python_bin or python_bin)
    else:
        kb_python_bin = kb_python_bin or python_bin
    return agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin


def _shorten_desc(desc: str, max_len: int = 44) -> str:
    text = " ".join(desc.split())
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def format_optional_menu(
    optional_plugins: Sequence[PluginInfo],
    checked: Set[str],
) -> str:
    """Render the level-2 optional plugins menu table."""
    lines = [
        "",
        "=== 可选插件二级菜单（自动发现 plugins/optional/*）===",
    ]
    if not optional_plugins:
        lines.append("  （当前 plugins/optional/ 下未发现可选插件）")
    else:
        for idx, p in enumerate(optional_plugins, start=1):
            mark = "x" if p.dir_name in checked else " "
            lines.append(
                f"  [{idx}] [{mark}] {p.dir_name} (v{p.version}) - {_shorten_desc(p.description)}"
            )
    lines.extend(
        [
            "",
            "操作：输入编号切换勾选（支持空格/逗号多选，如 1 3）| a 全选 | n 全不选 | c 确认安装（含核心底座）| b 返回一级菜单",
        ]
    )
    return "\n".join(lines)


def _run_optional_submenu(
    core_plugins: Sequence[PluginInfo],
    optional_plugins: Sequence[PluginInfo],
    checked: Set[str],
) -> Optional[List[PluginInfo]]:
    """Interactive level-2 menu. Returns selected PluginInfo list on confirm, or None to go back."""
    while True:
        print(format_optional_menu(optional_plugins, checked))
        cmd = _prompt("请选择", "c").strip().lower()
        if cmd in ("b", "back", "0"):
            return None
        if cmd == "a":
            checked.update(p.dir_name for p in optional_plugins)
            continue
        if cmd == "n":
            checked.clear()
            continue
        if cmd == "c":
            selected = list(core_plugins) + [p for p in optional_plugins if p.dir_name in checked]
            return selected

        # Parse one or more numeric indices separated by spaces or commas
        raw_tokens = cmd.replace(",", " ").split()
        valid_any = False
        for tok in raw_tokens:
            if tok.isdigit():
                idx = int(tok)
                if 1 <= idx <= len(optional_plugins):
                    target = optional_plugins[idx - 1].dir_name
                    if target in checked:
                        checked.remove(target)
                    else:
                        checked.add(target)
                    valid_any = True
        if not valid_any:
            print("  ! 无效输入，请输入插件编号、a、n、c 或 b。")


def _run_interactive_menu(
    args: argparse.Namespace,
    core_plugins: Sequence[PluginInfo],
    optional_plugins: Sequence[PluginInfo],
) -> int:
    agy_config_dir = args.agy_config_dir
    griffin_root = args.griffin_root
    rp_root = args.rp_root
    python_bin = args.python_bin
    kb_python_bin = args.kb_python_bin or python_bin

    # Pre-check optional plugins that are enabled by default (e.g. gfl-griffin-home)
    checked_optional: Set[str] = {p.dir_name for p in optional_plugins if p.default_enabled}

    while True:
        core_names = ", ".join(p.dir_name for p in core_plugins) or "无"
        print("\n==========================================")
        print("   Griffin Agent Suite 安装管理菜单")
        print("==========================================")
        print(f"  [1] 安装核心底座（gfl_core + {core_names}）")
        print(
            f"  [2] 进入可选插件二级菜单（已发现 {len(optional_plugins)} 个，当前勾选 {len(checked_optional)} 个）"
        )
        print(
            f"  [3] 一键安装全部（核心 + 全部 {len(optional_plugins)} 个可选插件）"
        )
        print("  [4] 卸载已安装组件")
        print("  [0] 退出")
        choice = _prompt("请选择操作", "2").strip()

        if choice == "0":
            print("已退出安装器。")
            return 0

        if choice == "1":
            selected = list(core_plugins)
            agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin = _prompt_paths(
                agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin, include_kb=False
            )
            return _perform_install(
                selected,
                agy_config_dir=agy_config_dir,
                griffin_root=griffin_root,
                rp_root=rp_root,
                python_bin=python_bin,
                kb_python_bin=kb_python_bin,
            )

        if choice == "2":
            selected_opt = _run_optional_submenu(core_plugins, optional_plugins, checked_optional)
            if selected_opt is None:
                continue
            has_kb = any(p.dir_name == "gfl-kb" for p in selected_opt)
            agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin = _prompt_paths(
                agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin, include_kb=has_kb
            )
            return _perform_install(
                selected_opt,
                agy_config_dir=agy_config_dir,
                griffin_root=griffin_root,
                rp_root=rp_root,
                python_bin=python_bin,
                kb_python_bin=kb_python_bin,
            )

        if choice == "3":
            selected = list(core_plugins) + list(optional_plugins)
            has_kb = any(p.dir_name == "gfl-kb" for p in selected)
            agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin = _prompt_paths(
                agy_config_dir, griffin_root, rp_root, python_bin, kb_python_bin, include_kb=has_kb
            )
            return _perform_install(
                selected,
                agy_config_dir=agy_config_dir,
                griffin_root=griffin_root,
                rp_root=rp_root,
                python_bin=python_bin,
                kb_python_bin=kb_python_bin,
            )

        if choice == "4":
            agy_config_dir = _prompt("要卸载的 Antigravity config dir", agy_config_dir)
            agy_dir = Path(agy_config_dir).expanduser().resolve()
            all_plugins = list(core_plugins) + list(optional_plugins)
            return _uninstall(agy_dir, all_plugins)

        print("  ! 无效选项，请输入 0-4。")


def _print_discovered_plugins(
    core_plugins: Sequence[PluginInfo],
    optional_plugins: Sequence[PluginInfo],
) -> None:
    print("Core plugins (plugins/core/*):")
    for p in core_plugins:
        print(f"  - {p.dir_name} (v{p.version}) [aliases: {', '.join(p.aliases)}]: {p.description}")
    print("\nOptional plugins (plugins/optional/*):")
    for idx, p in enumerate(optional_plugins, start=1):
        default_tag = "default-on" if p.default_enabled else "optional"
        print(
            f"  {idx}. {p.dir_name} (v{p.version}, {default_tag}) [aliases: {', '.join(p.aliases)}]: {p.description}"
        )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Install or uninstall Griffin Agent Suite plugins and core runtime."
    )
    p.add_argument(
        "--non-interactive",
        action="store_true",
        help="Run without interactive prompts using CLI arguments and defaults.",
    )
    p.add_argument(
        "--list-plugins",
        action="store_true",
        help="List all dynamically discovered core and optional plugins and exit.",
    )
    p.add_argument(
        "--agy-config-dir",
        default=str(Path.home() / ".gemini" / "config"),
        help="Target Antigravity config directory (default: ~/.gemini/config).",
    )
    p.add_argument(
        "--griffin-root",
        default=str(Path.home() / "griffin_workspace" / "griffin"),
        help="Target Griffin Home data directory (default: ~/griffin_workspace/griffin).",
    )
    p.add_argument(
        "--rp-root",
        default=str(Path.home() / "griffin_workspace" / "rp"),
        help="Target RP assets & memory root directory (default: ~/griffin_workspace/rp).",
    )
    p.add_argument(
        "--python-bin",
        default=sys.executable,
        help="Python 3 executable for stdlib MCP servers (default: current interpreter).",
    )
    p.add_argument(
        "--kb-python-bin",
        default="",
        help="Optional Python executable with KB/GPU dependencies for gfl-kb.",
    )
    p.add_argument(
        "--modules",
        default="voice,home",
        help="Comma-separated modules to install (auto-discovered short aliases or full plugin names), 'core', or 'all' (default: voice,home).",
    )
    p.add_argument(
        "--uninstall",
        action="store_true",
        help="Uninstall selected Griffin Agent Suite plugins and gfl_core.",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    core_plugins, optional_plugins = discover_plugins()

    if args.list_plugins:
        _print_discovered_plugins(core_plugins, optional_plugins)
        return 0

    if not args.non_interactive and not args.uninstall and sys.stdin.isatty():
        return _run_interactive_menu(args, core_plugins, optional_plugins)

    try:
        selected_plugins = _parse_modules(args.modules, core_plugins, optional_plugins)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.uninstall:
        agy_dir = Path(args.agy_config_dir).expanduser().resolve()
        return _uninstall(agy_dir, selected_plugins)

    return _perform_install(
        selected_plugins,
        agy_config_dir=args.agy_config_dir,
        griffin_root=args.griffin_root,
        rp_root=args.rp_root,
        python_bin=args.python_bin,
        kb_python_bin=args.kb_python_bin or args.python_bin,
    )


if __name__ == "__main__":
    raise SystemExit(main())
