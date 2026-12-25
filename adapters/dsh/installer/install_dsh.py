#!/usr/bin/env python3
"""跨平台（Windows + Linux/macOS）gfl-voice + 格里芬家园 dsh 一键安装与卸载脚本。

纯 Python 3 标准库实现，支持全命令行参数自动调用与 `--uninstall` 安全回滚。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

YAML_START_MARK = "# === GFL-VOICE-DSH:START ==="
YAML_END_MARK = "# === GFL-VOICE-DSH:END ==="
MD_START_MARK = "<!-- GFL-VOICE-DSH:START -->"
MD_END_MARK = "<!-- GFL-VOICE-DSH:END -->"

ALIAS_MAP: Dict[str, str] = {
    "m4": "M4A1",
    "m4a1": "M4A1",
    "ar15": "AR15",
    "ar-15": "AR15",
    "15": "AR15",
    "sop": "M4 SOPMOD II",
    "sop2": "M4 SOPMOD II",
    "m4 sopmod ii": "M4 SOPMOD II",
    "m16": "M16A1",
    "m16a1": "M16A1",
    "16": "M16A1",
    "ro": "RO635",
    "ro635": "RO635",
    "45": "UMP45",
    "ump45": "UMP45",
    "9": "UMP9",
    "ump9": "UMP9",
    "416": "HK416",
    "hk416": "HK416",
    "可露凯": "HK416",
    "g11": "G11",
    "睡鼠": "G11",
}


def ensure_utf8_stdio() -> None:
    for s in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, s, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def parse_bool(val: str) -> bool:
    low = (val or "").strip().lower()
    if low in ("1", "true", "yes", "on", "y"):
        return True
    if low in ("0", "false", "no", "off", "n"):
        return False
    raise argparse.ArgumentTypeError(f"无效布尔值: {val!r}（请传 true 或 false）")


def to_posix(p: Path | str) -> str:
    return Path(p).expanduser().resolve().as_posix()


def yaml_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def resolve_dsh_home(override: Optional[str] = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    env_home = os.environ.get("DSH_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".dsh").resolve()


def resolve_patch_path(dsh_home: Path, target_scope: str) -> Path:
    scope = (target_scope or "global").strip()
    if scope == "global":
        return dsh_home / "cordis.patch.yml"
    if scope.startswith("profile:"):
        prof = scope.split(":", 1)[1].strip()
        if not prof or "/" in prof or "\\" in prof or ".." in prof:
            raise ValueError(f"非法 profile 名称: {prof!r}")
        return dsh_home / "profiles" / prof / "cordis.patch.yml"
    raise ValueError(f"不支持的 --target-scope: {target_scope!r}（应为 global 或 profile:<name>）")


def _discover_card_index(assets_dir: Path) -> Dict[str, str]:
    cards: Dict[str, str] = {}
    chars_dir = assets_dir / "characters"
    if chars_dir.is_dir():
        for fp in sorted(chars_dir.rglob("*.json")):
            stem = fp.stem
            canonical = ALIAS_MAP.get(stem.lower(), stem)
            cards[canonical] = to_posix(fp)
    return cards


def _find_kb_paths(assets_dir: Path) -> Dict[str, Optional[str]]:
    kb_dir = assets_dir / "knowledge_base"
    svc = kb_dir / "kb_service"
    gfl1 = next((p for p in (kb_dir / "gfl1_kb.db", kb_dir / "kb_export" / "gfl1_kb.db") if p.is_file()), None)
    gfl2 = next((p for p in (kb_dir / "gfl2_kb.db", kb_dir / "kb_export" / "gfl2_kb.db") if p.is_file()), None)
    return {
        "kb_service_dir": to_posix(svc) if (svc / "mcp_server.py").is_file() else None,
        "kb_db_gfl1": to_posix(gfl1) if gfl1 else None,
        "kb_db_gfl2": to_posix(gfl2) if gfl2 else None,
    }


def _build_cordis_block(
    *,
    python_exe: str,
    mcp_script: Path,
    state_path: Path,
    griffin_root: Path,
    assets_dir: Path,
    kb_paths: Dict[str, Optional[str]],
    plugin_entry: Optional[Path],
    hf_home: Optional[Path] = None,
) -> str:
    env_items: List[tuple[str, str]] = [
        ("PYTHONUTF8", "1"),
        ("PYTHONIOENCODING", "utf-8"),
        ("GFL_VOICE_STATE", to_posix(state_path)),
        ("GRIFFIN_ROOT", to_posix(griffin_root)),
        ("KB_ASSETS_ROOT", to_posix(assets_dir)),
    ]
    if kb_paths.get("kb_service_dir"):
        env_items.append(("GFL_KB_SERVICE_DIR", str(kb_paths["kb_service_dir"])))
    if kb_paths.get("kb_db_gfl1"):
        env_items.append(("KB_DB_GFL1", str(kb_paths["kb_db_gfl1"])))
    if kb_paths.get("kb_db_gfl2"):
        env_items.append(("KB_DB_GFL2", str(kb_paths["kb_db_gfl2"])))
    if hf_home:
        env_items.append(("HF_HOME", to_posix(hf_home)))

    lines = [
        YAML_START_MARK,
        "- insert:",
        "    - id: mcp-gfl-voice-kb",
        "      name: '@deepseek-ai/dsh-mcp-client'",
        "      config:",
        "        transport: stdio",
        "        serverName: gfl_voice_kb",
        f"        command: {yaml_quote(Path(python_exe).as_posix())}",
        "        args:",
        f"          - {yaml_quote(to_posix(mcp_script))}",
        "        env:",
    ]
    for k, v in env_items:
        lines.append(f"          {k}: {yaml_quote(v)}")
    lines.append("        toolCallTimeoutMs: 120000")

    if plugin_entry is not None:
        lines.extend(
            [
                "    - id: gfl-voice-session-var",
                f"      name: {yaml_quote(to_posix(plugin_entry))}",
            ]
        )
    lines.append(YAML_END_MARK)
    return "\n".join(lines) + "\n"


def _merge_marked_block(existing: str, start_mark: str, end_mark: str, new_block: str, empty_fallback: str = "") -> str:
    pattern = re.compile(
        re.escape(start_mark) + r".*?" + re.escape(end_mark) + r"\r?\n?",
        re.DOTALL,
    )
    cleaned = pattern.sub("", existing or "")
    if not new_block:
        stripped = cleaned.strip()
        return (stripped + "\n") if stripped else empty_fallback

    # If existing YAML was literally `[]`, replace it with our list entries
    if cleaned.strip() == "[]":
        return new_block

    if cleaned and not cleaned.endswith("\n"):
        cleaned += "\n"
    if cleaned.strip():
        return cleaned.rstrip("\n") + "\n\n" + new_block
    return new_block


def _backup_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    bak = path.with_name(path.name + ".bak")
    shutil.copy2(path, bak)
    return str(bak)


def _fallback_agents_md() -> str:
    return """# 全局少女前线角色播报与格里芬家园规则（dsh 版）

- 当前会话 ID：`{{sessionId}}`（未启用插件时回落 `default`）
- 配置文件：`<STATE_PATH>`（通过 MCP 工具 `gfl_state_get` / `gfl_state_update` 读写）
- 格里芬家园：`<GRIFFIN_ROOT>`（通过 MCP 工具 `griffin_*` 读写）
- 会话记忆：通过 MCP 工具 `gfl_session_memory_read` / `gfl_session_memory_write` 读写，避免触碰 `workspace-write` 沙箱外写限制。

## 模式分流
1. 首次响应前调用 `gfl_state_get` 检查 `muted` 与分会话 `chat_mode`（优先 `session_chat_modes["{{sessionId}}"]`，否则回退全局 `chat_mode`）。
2. **工作模式（`chat_mode == false`）**：客观完成工程任务，最终回复按当前角色口吻自然播报并 100% 保留技术事实；严禁读取格里芬家目录，仅允许 `griffin_write_session_summary` 单向写纪要。
3. **Chat 模式（`chat_mode == true`）**：直接以当前角色口吻交流，解锁 `griffin_*` 全部家园互动与 `.objct` 物品工具，复杂编码任务可派发子代理。
4. **Gchat 多人群聊模式**：使用 `griffin_gchat_start` / `griffin_gchat_append` / `griffin_gchat_read` / `griffin_gchat_close` 场控轮次落盘。
"""


def _fallback_skill_md() -> str:
    return """---
name: gfl-voice-config
description: 管理 dsh 下的 gfl-voice 角色播报、Chat 模式、显存知识库模式与格里芬家园配置。
---

# gfl-voice-config（dsh 版）

所有配置变更优先调用 MCP 工具 `gfl_state_get`、`gfl_state_update`、`set_gpu_kb_mode`，无需直接编辑沙箱外文件：

- 切换角色：`gfl_state_update(patch={"active_character": "HK416"})`（支持 416 / 45 / M4 / SOP2 等别名自动归一）
- 切换当前会话 Chat 模式：`gfl_state_update(patch={"session_chat_modes": {"{{sessionId}}": true}})`
- 调整浓度：`gfl_state_update(patch={"intensity": "light" | "medium" | "heavy"})`
- 静音/恢复：`gfl_state_update(patch={"muted": true | false})`
- 显存模式切换：`set_gpu_kb_mode(enabled=true | false)`（若未安装显存依赖，请运行 `<INSTALL_DIR>/installer/install_gpu_kb.py`）
"""


def _render_template(text: str, install_dir: Path, griffin_root: Path, state_path: Path) -> str:
    install_str = to_posix(install_dir)
    griffin_str = to_posix(griffin_root)
    state_str = to_posix(state_path)
    return (
        text.replace("{{INSTALL_DIR}}", install_str)
        .replace("<INSTALL_DIR>", install_str)
        .replace("{{GRIFFIN_ROOT}}", griffin_str)
        .replace("<GRIFFIN_ROOT>", griffin_str)
        .replace("{{STATE_PATH}}", state_str)
        .replace("<STATE_PATH>", state_str)
    )


def _copy_tree_merge(src: Path, dst: Path) -> List[str]:
    copied: List[str] = []
    if not src.is_dir():
        return copied
    for root, _dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        if "__pycache__" in rel.parts:
            continue
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for fn in files:
            if fn.endswith(".pyc"):
                continue
            sp = Path(root) / fn
            dp = target_dir / fn
            shutil.copy2(sp, dp)
            copied.append(str(dp))
    return copied


def do_install(args: argparse.Namespace) -> Dict[str, Any]:
    bundle_root = Path(__file__).resolve().parent.parent
    payload_dir = bundle_root / "payload"
    dsh_home = resolve_dsh_home(args.dsh_home)
    install_dir = Path(args.install_dir).expanduser().resolve()
    griffin_root = Path(args.griffin_root).expanduser().resolve()
    patch_path = resolve_patch_path(dsh_home, args.target_scope)

    install_dir.mkdir(parents=True, exist_ok=True)

    # 1. 复制脚本、插件、agents、资产
    scripts_dst = install_dir / "scripts"
    _copy_tree_merge(payload_dir / "scripts", scripts_dst)

    plugin_dst = install_dir / "plugin-gfl-voice"
    _copy_tree_merge(payload_dir / "dsh" / "plugin-gfl-voice", plugin_dst)

    agents_src = payload_dir / "dsh" / "agents"
    installed_agents: List[str] = []
    if agents_src.is_dir():
        _copy_tree_merge(agents_src, install_dir / "agents")
        installed_agents = _copy_tree_merge(agents_src, dsh_home / "agents")

    assets_dst = install_dir / "assets"
    if (payload_dir / "assets").is_dir():
        _copy_tree_merge(payload_dir / "assets", assets_dst)
    else:
        assets_dst.mkdir(parents=True, exist_ok=True)

    # 复制 installer 自身以便后续运行 install_gpu_kb.py / verify_install.py
    _copy_tree_merge(bundle_root / "installer", install_dir / "installer")

    # 2. 生成干净的 state.json
    state_path = install_dir / "state.json"
    kb_paths = _find_kb_paths(assets_dst)
    card_index = _discover_card_index(assets_dst)
    char_norm = ALIAS_MAP.get(args.character.strip().lower(), args.character.strip()) or "HK416"

    state_data: Dict[str, Any] = {
        "active_character": char_norm,
        "intensity": args.intensity,
        "chat_mode": bool(args.chat_mode),
        "session_chat_modes": {},
        "active_gchats": {},
        "subagent_model": args.subagent_model,
        "gchat_subagent_model": args.gchat_model,
        "task_subagent_model": args.task_model,
        "gpu_kb_mode": bool(args.gpu_mode),
        "griffin_root": to_posix(griffin_root),
        "griffin_max_gb": float(args.griffin_max_gb),
        "skip_trivial": False,
        "muted": False,
        "anti_repetition": True,
        "context_isolation": True,
        "assets_root": to_posix(assets_dst),
        "quotes_dir": to_posix(assets_dst / "quotes"),
        "memory_dir": to_posix(install_dir / "mem"),
        "card_index": card_index,
    }
    for k, v in kb_paths.items():
        if v:
            state_data[k] = v

    (install_dir / "mem").mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 3. 初始化格里芬家园
    griffin_script = scripts_dst / "griffin_home.py"
    init_proc = subprocess.run(
        [args.python_exe, str(griffin_script), "--root", str(griffin_root), "--state", str(state_path), "init"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    griffin_init = json.loads(init_proc.stdout)

    # 4. 安全合并 cordis.patch.yml
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    patch_backup = _backup_file(patch_path)
    existing_patch = patch_path.read_text(encoding="utf-8") if patch_path.is_file() else ""
    plugin_entry = (plugin_dst / "index.mjs") if (args.enable_cordis_plugin and (plugin_dst / "index.mjs").is_file()) else None
    cordis_block = _build_cordis_block(
        python_exe=args.python_exe,
        mcp_script=scripts_dst / "voice_kb_mcp.py",
        state_path=state_path,
        griffin_root=griffin_root,
        assets_dir=assets_dst,
        kb_paths=kb_paths,
        plugin_entry=plugin_entry,
    )
    merged_patch = _merge_marked_block(existing_patch, YAML_START_MARK, YAML_END_MARK, cordis_block, empty_fallback="[]\n")
    patch_path.write_text(merged_patch, encoding="utf-8")

    # 5. 安全更新 ~/.dsh/AGENTS.md
    agents_md_path = dsh_home / "AGENTS.md"
    agents_md_backup = _backup_file(agents_md_path)
    src_agents_md = payload_dir / "dsh" / "AGENTS.md"
    agents_tpl = src_agents_md.read_text(encoding="utf-8") if src_agents_md.is_file() else _fallback_agents_md()
    rendered_agents = _render_template(agents_tpl, install_dir, griffin_root, state_path).strip()
    agents_block = f"{MD_START_MARK}\n{rendered_agents}\n{MD_END_MARK}\n"
    existing_agents_md = agents_md_path.read_text(encoding="utf-8") if agents_md_path.is_file() else ""
    agents_md_path.parent.mkdir(parents=True, exist_ok=True)
    agents_md_path.write_text(
        _merge_marked_block(existing_agents_md, MD_START_MARK, MD_END_MARK, agents_block),
        encoding="utf-8",
    )

    # 6. 安装 ~/.dsh/skills/gfl-voice-config/SKILL.md
    skill_dst = dsh_home / "skills" / "gfl-voice-config" / "SKILL.md"
    skill_dst.parent.mkdir(parents=True, exist_ok=True)
    src_skill = payload_dir / "dsh" / "skills" / "gfl-voice-config" / "SKILL.md"
    skill_tpl = src_skill.read_text(encoding="utf-8") if src_skill.is_file() else _fallback_skill_md()
    skill_dst.write_text(_render_template(skill_tpl, install_dir, griffin_root, state_path), encoding="utf-8")

    return {
        "ok": True,
        "action": "install",
        "install_dir": to_posix(install_dir),
        "state_path": to_posix(state_path),
        "griffin_root": to_posix(griffin_root),
        "griffin_initialized_homes": griffin_init.get("initialized_homes", []),
        "target_scope": args.target_scope,
        "cordis_patch_path": to_posix(patch_path),
        "cordis_patch_backup": patch_backup,
        "cordis_plugin_enabled": plugin_entry is not None,
        "agents_md_path": to_posix(agents_md_path),
        "agents_md_backup": agents_md_backup,
        "skill_path": to_posix(skill_dst),
        "installed_agents": installed_agents,
        "active_character": char_norm,
        "chat_mode": bool(args.chat_mode),
        "gpu_kb_mode": bool(args.gpu_mode),
        "kb_paths": kb_paths,
    }


def do_uninstall(args: argparse.Namespace) -> Dict[str, Any]:
    dsh_home = resolve_dsh_home(args.dsh_home)
    install_dir = Path(args.install_dir).expanduser().resolve()
    patch_path = resolve_patch_path(dsh_home, args.target_scope)

    removed: List[str] = []

    if patch_path.is_file():
        _backup_file(patch_path)
        existing = patch_path.read_text(encoding="utf-8")
        cleaned = _merge_marked_block(existing, YAML_START_MARK, YAML_END_MARK, "", empty_fallback="[]\n")
        patch_path.write_text(cleaned, encoding="utf-8")
        removed.append(f"cordis_patch_block:{patch_path}")

    agents_md_path = dsh_home / "AGENTS.md"
    if agents_md_path.is_file():
        _backup_file(agents_md_path)
        existing = agents_md_path.read_text(encoding="utf-8")
        cleaned = _merge_marked_block(existing, MD_START_MARK, MD_END_MARK, "", empty_fallback="")
        agents_md_path.write_text(cleaned, encoding="utf-8")
        removed.append(f"agents_md_block:{agents_md_path}")

    skill_dir = dsh_home / "skills" / "gfl-voice-config"
    if skill_dir.is_dir():
        shutil.rmtree(skill_dir)
        removed.append(str(skill_dir))

    if args.purge and install_dir.is_dir():
        shutil.rmtree(install_dir)
        removed.append(str(install_dir))

    return {
        "ok": True,
        "action": "uninstall",
        "target_scope": args.target_scope,
        "purged_install_dir": bool(args.purge),
        "removed": removed,
        "note": "格里芬家园目录（--griffin-root）已保留未被删除，以防误删用户对话记忆与 .objct 物品。",
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="gfl-voice + 格里芬家园 dsh 跨平台安装器")
    p.add_argument("--install-dir", default=str(Path.home() / ".dsh" / "gfl-voice"), help="安装目录（默认 ~/.dsh/gfl-voice）")
    p.add_argument("--griffin-root", default=str(Path.home() / "griffin"), help="格里芬家园目录（默认 ~/griffin）")
    p.add_argument("--griffin-max-gb", type=float, default=5.0, help="格里芬目录容量上限 GB（默认 5）")
    p.add_argument("--target-scope", default="global", help="写入范围：global（~/.dsh/cordis.patch.yml）或 profile:<name>")
    p.add_argument("--character", default="HK416", help="默认激活角色（默认 HK416）")
    p.add_argument("--intensity", default="medium", choices=["light", "medium", "heavy"], help="角色语气浓度（默认 medium）")
    p.add_argument("--chat-mode", type=parse_bool, default=False, help="全局默认 Chat 模式（true/false，默认 false）")
    p.add_argument("--subagent-model", default="", help="工作模式播报子代理模型")
    p.add_argument("--gchat-model", default="", help="Gchat 多人群聊子代理模型")
    p.add_argument("--task-model", default="inherit", help="Chat 模式任务子代理模型（默认 inherit）")
    p.add_argument("--enable-cordis-plugin", type=parse_bool, default=True, help="是否挂载 @local/dsh-gfl-voice 插件（true/false，默认 true）")
    p.add_argument("--gpu-mode", type=parse_bool, default=False, help="初始显存模式（true/false，默认 false）")
    p.add_argument("--python-exe", default=sys.executable, help="MCP 使用的 Python 可执行文件路径")
    p.add_argument("--dsh-home", default=None, help="覆盖 ~/.dsh 目录（默认读 DSH_HOME 或 ~/.dsh）")
    p.add_argument("--uninstall", action="store_true", help="一键回滚卸载")
    p.add_argument("--purge", action="store_true", help="配合 --uninstall 删除 --install-dir（仍保留格里芬家园）")
    return p


def main(argv=None) -> int:
    ensure_utf8_stdio()
    args = _build_parser().parse_args(argv)
    try:
        res = do_uninstall(args) if args.uninstall else do_install(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
