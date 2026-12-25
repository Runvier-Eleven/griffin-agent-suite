#!/usr/bin/env python3
"""跨平台（Windows + Linux/macOS）显存知识库安装与回滚脚本（纯标准库驱动）。

功能：
1. 在 <install_dir>/.venv_kb 创建独立 Python 虚拟环境；
2. 安装 torch（指定 --cuda-index，如 cu124 / cu121 / cpu）、sentence-transformers、sqlite-vec；
3. 预热下载 BAAI/bge-base-zh-v1.5 与 BAAI/bge-reranker-v2-m3（支持 --hf-mirror）；
4. 自动切换 cordis.patch.yml 中 mcp-gfl-voice-kb 的 command 为 venv Python，并将 state.json 的 gpu_kb_mode 置为 true；
5. 支持 --disable 一键切回系统 Python 与零显存模式。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import venv
from pathlib import Path
from typing import Any, Dict, Optional

YAML_START_MARK = "# === GFL-VOICE-DSH:START ==="
YAML_END_MARK = "# === GFL-VOICE-DSH:END ==="


def ensure_utf8_stdio() -> None:
    for s in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, s, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def to_posix(p: Path | str) -> str:
    return Path(p).expanduser().resolve().as_posix()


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
        return dsh_home / "profiles" / prof / "cordis.patch.yml"
    raise ValueError(f"不支持的 --target-scope: {target_scope!r}")


def venv_python_path(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _update_cordis_command(patch_path: Path, new_python: str, hf_home: Optional[Path] = None) -> bool:
    if not patch_path.is_file():
        return False
    text = patch_path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"(" + re.escape(YAML_START_MARK) + r".*?" + re.escape(YAML_END_MARK) + r")",
        re.DOTALL,
    )
    m = pattern.search(text)
    if not m:
        return False

    block = m.group(1)
    py_posix = Path(new_python).expanduser().resolve().as_posix()
    new_block, count = re.subn(
        r"(^\s*command:\s*)([^\n]+)",
        rf"\1'{py_posix}'",
        block,
        count=1,
        flags=re.MULTILINE,
    )
    if count == 0:
        return False

    if hf_home is not None:
        hf_val = to_posix(hf_home)
        if re.search(r"^\s*HF_HOME\s*:", new_block, flags=re.MULTILINE):
            new_block = re.sub(
                r"(^\s*HF_HOME:\s*)([^\n]+)",
                rf"\1'{hf_val}'",
                new_block,
                count=1,
                flags=re.MULTILINE,
            )
        else:
            new_block = re.sub(
                r"(^\s*env:\s*\n)",
                rf"\1          HF_HOME: '{hf_val}'\n",
                new_block,
                count=1,
                flags=re.MULTILINE,
            )

    bak = patch_path.with_name(patch_path.name + ".bak")
    shutil.copy2(patch_path, bak)
    updated = text[: m.start()] + new_block + text[m.end() :]
    patch_path.write_text(updated, encoding="utf-8")
    return True


def _update_state(state_path: Path, gpu_enabled: bool, hf_home: Optional[Path] = None) -> Dict[str, Any]:
    st = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    st["gpu_kb_mode"] = bool(gpu_enabled)
    if hf_home is not None:
        st["hf_home"] = to_posix(hf_home)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)
    return st


def _run_cmd(cmd: list[str], env: Optional[Dict[str, str]] = None) -> None:
    subprocess.run(cmd, env=env, check=True)


def do_enable(args: argparse.Namespace) -> Dict[str, Any]:
    install_dir = Path(args.install_dir).expanduser().resolve()
    dsh_home = resolve_dsh_home(args.dsh_home)
    patch_path = resolve_patch_path(dsh_home, args.target_scope)
    state_path = install_dir / "state.json"
    venv_dir = install_dir / ".venv_kb"
    hf_home = install_dir / "hf_cache"
    hf_home.mkdir(parents=True, exist_ok=True)

    if not venv_python_path(venv_dir).is_file():
        builder = venv.EnvBuilder(with_pip=True)
        builder.create(str(venv_dir))

    vpy = venv_python_path(venv_dir)
    if not vpy.is_file():
        raise RuntimeError(f"虚拟环境创建失败，未找到 {vpy}")

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HOME"] = str(hf_home)
    if args.hf_mirror:
        env["HF_ENDPOINT"] = args.hf_mirror

    # 1. 升级 pip 并安装 torch + sentence-transformers + sqlite-vec
    _run_cmd([str(vpy), "-m", "pip", "install", "--upgrade", "pip"], env=env)
    torch_index = f"https://download.pytorch.org/whl/{args.cuda_index.strip()}"
    _run_cmd([str(vpy), "-m", "pip", "install", "torch", "--index-url", torch_index], env=env)
    _run_cmd([str(vpy), "-m", "pip", "install", "sentence-transformers", "sqlite-vec"], env=env)

    # 2. 预热下载模型
    warmed_up = False
    if not args.skip_warmup:
        warmup_code = (
            "from sentence_transformers import SentenceTransformer, CrossEncoder; "
            "SentenceTransformer('BAAI/bge-base-zh-v1.5'); "
            "CrossEncoder('BAAI/bge-reranker-v2-m3'); "
            "print('WARMUP_OK')"
        )
        _run_cmd([str(vpy), "-c", warmup_code], env=env)
        warmed_up = True

    # 3. 切换 cordis.patch.yml 与 state.json
    patch_updated = _update_cordis_command(patch_path, str(vpy), hf_home=hf_home)
    _update_state(state_path, gpu_enabled=True, hf_home=hf_home)

    return {
        "ok": True,
        "action": "enable_gpu_kb",
        "venv_python": to_posix(vpy),
        "cuda_index": args.cuda_index,
        "hf_mirror": args.hf_mirror,
        "hf_home": to_posix(hf_home),
        "warmed_up": warmed_up,
        "cordis_patch_path": to_posix(patch_path),
        "cordis_patch_updated": patch_updated,
        "state_path": to_posix(state_path),
        "gpu_kb_mode": True,
    }


def do_disable(args: argparse.Namespace) -> Dict[str, Any]:
    install_dir = Path(args.install_dir).expanduser().resolve()
    dsh_home = resolve_dsh_home(args.dsh_home)
    patch_path = resolve_patch_path(dsh_home, args.target_scope)
    state_path = install_dir / "state.json"

    patch_updated = _update_cordis_command(patch_path, args.system_python)
    _update_state(state_path, gpu_enabled=False)

    return {
        "ok": True,
        "action": "disable_gpu_kb",
        "system_python": to_posix(args.system_python),
        "cordis_patch_path": to_posix(patch_path),
        "cordis_patch_updated": patch_updated,
        "state_path": to_posix(state_path),
        "gpu_kb_mode": False,
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="gfl-voice 显存知识库（.venv_kb）跨平台安装与回滚脚本")
    p.add_argument("--install-dir", default=str(Path.home() / ".dsh" / "gfl-voice"), help="gfl-voice 安装目录")
    p.add_argument("--target-scope", default="global", help="cordis.patch.yml 范围：global 或 profile:<name>")
    p.add_argument("--dsh-home", default=None, help="覆盖 ~/.dsh 目录")
    p.add_argument("--cuda-index", default="cu124", help="PyTorch wheel 索引后缀（如 cu124 / cu121 / cpu，默认 cu124）")
    p.add_argument("--hf-mirror", default="https://hf-mirror.com", help="HuggingFace 镜像地址（传空字符串禁用）")
    p.add_argument("--skip-warmup", action="store_true", help="跳过模型预热下载")
    p.add_argument("--disable", action="store_true", help="一键切回零显存系统 Python")
    p.add_argument("--system-python", default=sys.executable, help="--disable 时切回的系统 Python 路径")
    return p


def main(argv=None) -> int:
    ensure_utf8_stdio()
    args = _build_parser().parse_args(argv)
    try:
        res = do_disable(args) if args.disable else do_enable(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
