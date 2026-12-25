#!/usr/bin/env python3
"""跨平台环境检测脚本（Windows / Linux / macOS，纯 Python 3 标准库）。

检测内容：
1. OS / 版本 / 架构、Python 版本（要求 >= 3.10）；
2. dsh 可执行文件路径与版本（兼容 Windows dsh.cmd / dsh.exe）；
3. ~/.dsh/（或 DSH_HOME）目录与全部 profile 列表；
4. 各 profile 已配置的 LLM providers / models（严格脱敏，绝不输出任何 API Key/Token/Secret）；
5. nvidia-smi GPU 型号、总显存 MB、CUDA 版本及目标磁盘可用空间；
6. 当前 bundle 携带的离线资产（gfl1_kb.db / gfl2_kb.db / kb_service / characters / quotes）。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|credential|authorization|bearer|cookie|private[_-]?key)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(r"^(sk-|pk-|ghp_|gho_|xox[baprs]-|AIza|Bearer\s+)", re.IGNORECASE)


def ensure_utf8_stdio() -> None:
    for s in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, s, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def resolve_dsh_home(override: Optional[str] = None) -> Path:
    if override:
        return Path(override).expanduser()
    env_home = os.environ.get("DSH_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".dsh"


def find_dsh_executable() -> Optional[str]:
    candidates = ["dsh", "dsh.cmd", "dsh.exe"] if os.name == "nt" else ["dsh"]
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found

    extra_paths: List[Path] = []
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        local_appdata = os.environ.get("LOCALAPPDATA")
        if appdata:
            extra_paths.append(Path(appdata) / "npm" / "dsh.cmd")
        if local_appdata:
            extra_paths.append(Path(local_appdata) / "pnpm" / "dsh.cmd")
            extra_paths.append(Path(local_appdata) / "Programs" / "dsh" / "dsh.exe")
    else:
        nvm_dir = Path.home() / ".nvm" / "versions" / "node"
        if nvm_dir.is_dir():
            for ver_dir in sorted(nvm_dir.iterdir(), reverse=True):
                extra_paths.append(ver_dir / "bin" / "dsh")
        extra_paths.extend([Path("/usr/local/bin/dsh"), Path.home() / ".local" / "bin" / "dsh"])

    for p in extra_paths:
        if p.is_file():
            return str(p)
    return None


def get_dsh_version(dsh_bin: Optional[str]) -> Optional[str]:
    if not dsh_bin:
        return None
    try:
        cmd = ["cmd", "/c", dsh_bin, "--version"] if (os.name == "nt" and dsh_bin.lower().endswith(".cmd")) else [dsh_bin, "--version"]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        out = (res.stdout or res.stderr or "").strip()
        if out:
            return out.splitlines()[0].strip()
    except Exception:
        pass
    return None


def _is_safe_model_or_provider(val: str) -> bool:
    v = val.strip().strip("'\"")
    if not v or len(v) > 120:
        return False
    if SECRET_VALUE_RE.search(v):
        return False
    if "process.env" in v or "!!js" in v:
        return False
    return True


def scan_profile_llm_info(profile_dir: Path) -> Dict[str, Any]:
    """扫描单个 profile 目录中配置的 LLM providers / models（严格脱敏）。"""
    providers: List[str] = []
    models: List[str] = []
    files_to_scan = [
        profile_dir / "cordis.patch.yml",
        profile_dir / "cordis.yml",
        profile_dir / "package.json",
    ]
    provider_re = re.compile(r"^\s*(?:provider|defaultProvider)\s*:\s*([^\n#]+)", re.IGNORECASE)
    model_re = re.compile(r"^\s*(?:model|defaultModel)\s*:\s*([^\n#]+)", re.IGNORECASE)
    llm_pkg_re = re.compile(r"@deepseek-ai/dsh-llm-([a-zA-Z0-9_-]+)")

    for fp in files_to_scan:
        if not fp.is_file():
            continue
        try:
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for line in text.splitlines():
            if SENSITIVE_KEY_RE.search(line):
                continue
            m_p = provider_re.match(line)
            if m_p:
                v = m_p.group(1).strip().strip("'\"")
                if _is_safe_model_or_provider(v) and v not in providers:
                    providers.append(v)
            m_m = model_re.match(line)
            if m_m:
                v = m_m.group(1).strip().strip("'\"")
                if _is_safe_model_or_provider(v) and v not in models:
                    models.append(v)
            for pkg_m in llm_pkg_re.finditer(line):
                pname = pkg_m.group(1)
                if pname not in providers:
                    providers.append(pname)

    return {
        "name": profile_dir.name,
        "path": str(profile_dir),
        "has_patch_yml": (profile_dir / "cordis.patch.yml").is_file(),
        "providers": providers,
        "models": models,
    }


def detect_gpu() -> Dict[str, Any]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"available": False, "gpus": [], "cuda_version": None}
    gpus: List[Dict[str, Any]] = []
    cuda_ver: Optional[str] = None
    try:
        res = subprocess.run(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2:
                    try:
                        mem_mb = int(float(parts[1]))
                    except ValueError:
                        mem_mb = 0
                    gpus.append({"name": parts[0], "memory_total_mb": mem_mb})
        res2 = subprocess.run([smi], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        if res2.returncode == 0:
            m = re.search(r"CUDA Version:\s*([0-9.]+)", res2.stdout)
            if m:
                cuda_ver = m.group(1)
    except Exception:
        pass
    return {"available": len(gpus) > 0, "gpus": gpus, "cuda_version": cuda_ver}


def detect_disk(target_dir: Path) -> Dict[str, Any]:
    probe = target_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return {
            "path": str(probe),
            "total_gb": round(usage.total / (1024 ** 3), 2),
            "used_gb": round(usage.used / (1024 ** 3), 2),
            "free_gb": round(usage.free / (1024 ** 3), 2),
        }
    except Exception as exc:
        return {"path": str(probe), "error": str(exc)}


def detect_bundle_assets(bundle_root: Path) -> Dict[str, Any]:
    assets_dir = bundle_root / "payload" / "assets"
    kb_dir = assets_dir / "knowledge_base"
    gfl1_db = next(
        (p for p in (kb_dir / "gfl1_kb.db", kb_dir / "kb_export" / "gfl1_kb.db") if p.is_file()),
        None,
    )
    gfl2_db = next(
        (p for p in (kb_dir / "gfl2_kb.db", kb_dir / "kb_export" / "gfl2_kb.db") if p.is_file()),
        None,
    )
    return {
        "bundle_root": str(bundle_root),
        "assets_dir_exists": assets_dir.is_dir(),
        "has_kb_service": (kb_dir / "kb_service" / "mcp_server.py").is_file(),
        "has_gfl1_db": gfl1_db is not None,
        "gfl1_db_size_mb": round(gfl1_db.stat().st_size / (1024 ** 2), 2) if gfl1_db else 0.0,
        "has_gfl2_db": gfl2_db is not None,
        "gfl2_db_size_mb": round(gfl2_db.stat().st_size / (1024 ** 2), 2) if gfl2_db else 0.0,
        "has_characters": (assets_dir / "characters").is_dir(),
        "has_quotes": (assets_dir / "quotes").is_dir(),
        "has_cordis_plugin": (bundle_root / "payload" / "dsh" / "plugin-gfl-voice" / "index.mjs").is_file(),
    }


def collect_report(dsh_home: Path, target_dir: Path, bundle_root: Path) -> Dict[str, Any]:
    dsh_bin = find_dsh_executable()
    dsh_ver = get_dsh_version(dsh_bin)

    profiles: List[Dict[str, Any]] = []
    profiles_root = dsh_home / "profiles"
    if profiles_root.is_dir():
        for child in sorted(profiles_root.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name != "node_modules" and not child.name.startswith("."):
                profiles.append(scan_profile_llm_info(child))

    # Also scan global cordis.patch.yml for global providers/models (sanitized)
    global_patch = dsh_home / "cordis.patch.yml"
    global_info = scan_profile_llm_info(dsh_home) if global_patch.is_file() else {"providers": [], "models": []}

    py_ver = sys.version_info
    return {
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
        },
        "python": {
            "executable": sys.executable,
            "version": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
            "supported": (py_ver.major, py_ver.minor) >= (3, 10),
        },
        "dsh": {
            "found": dsh_bin is not None,
            "executable": dsh_bin,
            "version": dsh_ver,
            "home": str(dsh_home),
            "home_exists": dsh_home.is_dir(),
            "has_global_patch": global_patch.is_file(),
            "global_providers": global_info["providers"],
            "global_models": global_info["models"],
            "profiles": profiles,
        },
        "gpu": detect_gpu(),
        "disk": detect_disk(target_dir),
        "bundle_assets": detect_bundle_assets(bundle_root),
    }


def main(argv=None) -> int:
    ensure_utf8_stdio()
    p = argparse.ArgumentParser(description="GFL Voice + Griffin dsh 环境检测脚本")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p.add_argument("--dsh-home", default=None, help="覆盖 ~/.dsh 目录")
    p.add_argument("--target-dir", default=None, help="检查磁盘空间的目录（默认用户主目录）")
    args = p.parse_args(argv)

    dsh_home = resolve_dsh_home(args.dsh_home)
    target_dir = Path(args.target_dir).expanduser() if args.target_dir else Path.home()
    bundle_root = Path(__file__).resolve().parent.parent
    report = collect_report(dsh_home, target_dir, bundle_root)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"OS      : {report['os']['system']} {report['os']['release']} ({report['os']['machine']})")
        print(f"Python  : {report['python']['version']} ({'OK' if report['python']['supported'] else 'TOO OLD <3.10'}) - {report['python']['executable']}")
        print(f"dsh     : {report['dsh']['version'] or 'NOT FOUND'} ({report['dsh']['executable'] or '-'})")
        print(f"DSH_HOME: {report['dsh']['home']} (exists={report['dsh']['home_exists']}, profiles={len(report['dsh']['profiles'])})")
        for prof in report["dsh"]["profiles"]:
            print(f"  - profile `{prof['name']}`: providers={prof['providers']}, models={prof['models']}")
        gpu = report["gpu"]
        if gpu["available"]:
            gstr = ", ".join(f"{g['name']} ({g['memory_total_mb']} MB)" for g in gpu["gpus"])
            print(f"GPU     : {gstr} | CUDA {gpu['cuda_version'] or 'unknown'}")
        else:
            print("GPU     : 未检测到 NVIDIA GPU（默认使用零显存 FTS5 模式）")
        disk = report["disk"]
        print(f"Disk    : {disk.get('free_gb', '?')} GB free / {disk.get('total_gb', '?')} GB total ({disk.get('path')})")
        ba = report["bundle_assets"]
        print(f"Assets  : gfl1_kb={ba['has_gfl1_db']} ({ba['gfl1_db_size_mb']} MB), gfl2_kb={ba['has_gfl2_db']} ({ba['gfl2_db_size_mb']} MB), cordis_plugin={ba['has_cordis_plugin']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
