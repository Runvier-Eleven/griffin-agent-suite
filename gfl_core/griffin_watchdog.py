#!/usr/bin/env python3
"""On-demand single-instance local watchdog for Griffin asset integrity.

Features:
- Pure Python stdlib, zero external dependencies, zero GPU usage.
- On-demand single-instance daemon (PID file + fcntl.flock) with automatic idle timeout.
- NO systemd auto-install. Launched on demand by Griffin MCP tools or CLI.
- Acquires `.registry.lock` before scanning/quarantining (zero race with legal MCP writes).
- Default `quarantine` mode moves unauthorized dirs/files/clones immediately into
  `_meta/quarantine/<YYYYMMDD-HHMMSS>/`, logs to `_meta/watchdog_audit.jsonl`, and
  auto-purges quarantine entries older than `watchdog_quarantine_days` (default 7).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

CORE_DIR = Path(__file__).resolve().parent
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import is_plugin_enabled  # noqa: E402
from griffin_registry import (  # noqa: E402
    DEFAULT_GRIFFIN_ROOT,
    RegistryManager,
    TZ_SHANGHAI,
    now_iso,
)
from state_store import load_state  # noqa: E402


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _watchdog_paths(root: Path) -> Dict[str, Path]:
    reg_dir = root / "_meta" / "registry"
    return {
        "reg_dir": reg_dir,
        "pid_file": reg_dir / "watchdog.pid",
        "lock_file": reg_dir / ".watchdog.lock",
        "heartbeat_file": reg_dir / ".watchdog.heartbeat",
        "audit_file": root / "_meta" / "watchdog_audit.jsonl",
        "quarantine_dir": root / "_meta" / "quarantine",
    }


def touch_heartbeat(griffin_root: Optional[Path] = None) -> None:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    paths = _watchdog_paths(root)
    paths["reg_dir"].mkdir(parents=True, exist_ok=True)
    paths["heartbeat_file"].write_text(f"{time.time():.3f}\n", encoding="utf-8")


def _read_heartbeat(heartbeat_file: Path) -> float:
    try:
        if heartbeat_file.is_file():
            return float(heartbeat_file.read_text(encoding="utf-8").strip())
    except Exception:
        pass
    return 0.0


def _append_audit(audit_file: Path, record: Dict[str, Any]) -> None:
    audit_file.parent.mkdir(parents=True, exist_ok=True)
    with audit_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def purge_expired_quarantine(
    griffin_root: Optional[Path] = None,
    *,
    quarantine_days: int = 7,
) -> List[str]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    q_dir = root / "_meta" / "quarantine"
    if not q_dir.is_dir():
        return []
    cutoff = datetime.now(TZ_SHANGHAI) - timedelta(days=max(1, int(quarantine_days)))
    purged: List[str] = []
    for child in sorted(q_dir.iterdir()):
        if not child.is_dir():
            continue
        try:
            ts_str = child.name[:15]
            dt = datetime.strptime(ts_str, "%Y%m%d-%H%M%S").replace(tzinfo=TZ_SHANGHAI)
        except ValueError:
            dt = datetime.fromtimestamp(child.stat().st_mtime, tz=TZ_SHANGHAI)
        if dt < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            purged.append(child.name)
            _append_audit(
                root / "_meta" / "watchdog_audit.jsonl",
                {
                    "ts": now_iso(),
                    "event": "QUARANTINE_EXPIRED_PURGE",
                    "batch": child.name,
                    "retention_days": quarantine_days,
                },
            )
    return purged


def list_quarantine(griffin_root: Optional[Path] = None, limit: int = 50) -> Dict[str, Any]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    q_dir = root / "_meta" / "quarantine"
    batches: List[Dict[str, Any]] = []
    if q_dir.is_dir():
        for child in sorted(q_dir.iterdir(), reverse=True)[:limit]:
            if not child.is_dir():
                continue
            entries: List[str] = []
            for dp, dns, fns in os.walk(child):
                rel_d = Path(dp).relative_to(child)
                for fn in sorted(fns):
                    entries.append((rel_d / fn).as_posix() if str(rel_d) != "." else fn)
            batches.append({"batch": child.name, "path": str(child), "file_count": len(entries), "files": entries[:30]})
    audit_tail: List[Dict[str, Any]] = []
    audit_file = root / "_meta" / "watchdog_audit.jsonl"
    if audit_file.is_file():
        lines = [ln.strip() for ln in audit_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        for ln in lines[-limit:]:
            try:
                audit_tail.append(json.loads(ln))
            except Exception:
                pass
    return {
        "ok": True,
        "quarantine_dir": str(q_dir),
        "batch_count": len(batches),
        "batches": batches,
        "recent_audit": audit_tail,
    }


def scan_once(
    griffin_root: Optional[Path] = None,
    *,
    state_path: Optional[Path] = None,
    action: Optional[str] = None,
    quarantine_days: Optional[int] = None,
) -> Dict[str, Any]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    st = load_state(state_path)
    eff_action = (action or st.get("watchdog_action") or "quarantine").strip().lower()
    if eff_action not in ("quarantine", "purge", "audit"):
        eff_action = "quarantine"
    eff_days = int(quarantine_days if quarantine_days is not None else st.get("watchdog_quarantine_days", 7))

    reg = RegistryManager(griffin_root=root)
    if not reg.index_path.is_file():
        return {
            "ok": True,
            "skipped": True,
            "reason": "REGISTRY_NOT_INITIALIZED",
            "violation_count": 0,
            "violations": [],
            "actions_taken": [],
        }

    audit_file = root / "_meta" / "watchdog_audit.jsonl"
    q_dir = root / "_meta" / "quarantine"
    actions_taken: List[Dict[str, Any]] = []

    with reg.locked():
        # Run verification inside the same lock acquisition via internal logic
        report = _verify_unlocked(reg)
        violations = report.get("violations", [])
        batch_stamp = datetime.now(TZ_SHANGHAI).strftime("%Y%m%d-%H%M%S")
        batch_dir: Optional[Path] = None

        for v in violations:
            code = v.get("code")
            rel_path = v.get("rel_path")
            if not rel_path:
                _append_audit(audit_file, {"ts": now_iso(), "action": "ALERT", **v})
                actions_taken.append({"action": "ALERT", **v})
                continue

            target = (root / rel_path).resolve()
            # Safety check: never touch root or _meta
            if target == root or root not in target.parents or rel_path == "_meta" or rel_path.startswith("_meta/"):
                continue

            if code == "TAMPERED_SEAL":
                # High-priority audit alert; preserve tampered file evidence (do not destroy original)
                rec = {
                    "ts": now_iso(),
                    "severity": "HIGH",
                    "action": "TAMPER_ALERT",
                    **v,
                }
                _append_audit(audit_file, rec)
                actions_taken.append(rec)
                continue

            if code in ("UNREGISTERED_DIR", "UNREGISTERED_FILE", "CLONE_DETECTED"):
                if not target.exists():
                    continue
                if eff_action == "audit":
                    rec = {"ts": now_iso(), "action": "AUDIT_ONLY", **v}
                    _append_audit(audit_file, rec)
                    actions_taken.append(rec)
                elif eff_action == "purge":
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                    rec = {"ts": now_iso(), "action": "PURGED", **v}
                    _append_audit(audit_file, rec)
                    actions_taken.append(rec)
                else:
                    # quarantine
                    if batch_dir is None:
                        batch_dir = q_dir / batch_stamp
                        if batch_dir.exists():
                            batch_dir = q_dir / f"{batch_stamp}_{os.getpid()}"
                        batch_dir.mkdir(parents=True, exist_ok=True)
                    dest = batch_dir / rel_path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(target), str(dest))
                    rec = {
                        "ts": now_iso(),
                        "action": "QUARANTINED",
                        "quarantine_path": str(dest),
                        "retention_days": eff_days,
                        **v,
                    }
                    _append_audit(audit_file, rec)
                    actions_taken.append(rec)

    purged_batches = purge_expired_quarantine(root, quarantine_days=eff_days)
    return {
        "ok": True,
        "root": str(root),
        "mode": eff_action,
        "scanned": report.get("scanned", {}),
        "violation_count": len(violations),
        "violations": violations,
        "actions_taken": actions_taken,
        "purged_expired_batches": purged_batches,
    }


def _verify_unlocked(reg: RegistryManager) -> Dict[str, Any]:
    """Run shared RegistryManager tree verification while caller already holds reg.locked()."""
    return reg._verify_tree_unlocked(include_chain=False)


def watchdog_status(griffin_root: Optional[Path] = None, state_path: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    paths = _watchdog_paths(root)
    st = load_state(state_path)
    pid = None
    running = False
    if paths["pid_file"].is_file():
        try:
            pid = int(paths["pid_file"].read_text(encoding="utf-8").strip())
            running = _pid_is_alive(pid)
        except Exception:
            pid = None
            running = False
    hb = _read_heartbeat(paths["heartbeat_file"])
    idle_sec = round(max(0.0, time.time() - hb), 1) if hb > 0 else None
    return {
        "ok": True,
        "running": running,
        "pid": pid if running else None,
        "root": str(root),
        "action_mode": st.get("watchdog_action", "quarantine"),
        "quarantine_days": int(st.get("watchdog_quarantine_days", 7)),
        "idle_timeout_seconds": int(st.get("watchdog_idle_seconds", 600)),
        "seconds_since_heartbeat": idle_sec,
        "integrity_plugin_enabled": is_plugin_enabled("gfl-griffin-integrity"),
    }


def stop_watchdog(griffin_root: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    paths = _watchdog_paths(root)
    if not paths["pid_file"].is_file():
        return {"ok": True, "stopped": False, "message": "watchdog 未在运行"}
    try:
        pid = int(paths["pid_file"].read_text(encoding="utf-8").strip())
    except Exception:
        paths["pid_file"].unlink(missing_ok=True)
        return {"ok": True, "stopped": False, "message": "无效 PID 文件已清理"}
    if _pid_is_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(20):
                if not _pid_is_alive(pid):
                    break
                time.sleep(0.1)
        except OSError:
            pass
    paths["pid_file"].unlink(missing_ok=True)
    return {"ok": True, "stopped": True, "pid": pid}


def run_daemon_loop(
    griffin_root: Optional[Path] = None,
    *,
    state_path: Optional[Path] = None,
    interval: float = 5.0,
    idle_seconds: Optional[int] = None,
) -> int:
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    paths = _watchdog_paths(root)
    paths["reg_dir"].mkdir(parents=True, exist_ok=True)

    lock_f = paths["lock_file"].open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_f.close()
        return 0  # Already running

    st = load_state(state_path)
    max_idle = int(idle_seconds if idle_seconds is not None else st.get("watchdog_idle_seconds", 600))
    paths["pid_file"].write_text(f"{os.getpid()}\n", encoding="utf-8")
    touch_heartbeat(root)

    stop_flag = False

    def _on_term(_signum, _frame):
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)

    try:
        while not stop_flag:
            scan_once(root, state_path=state_path)
            hb = _read_heartbeat(paths["heartbeat_file"])
            if max_idle > 0 and hb > 0 and (time.time() - hb) >= max_idle:
                break
            sleep_end = time.time() + max(0.5, float(interval))
            while not stop_flag and time.time() < sleep_end:
                time.sleep(min(0.5, sleep_end - time.time()))
    finally:
        try:
            if paths["pid_file"].is_file() and paths["pid_file"].read_text(encoding="utf-8").strip() == str(os.getpid()):
                paths["pid_file"].unlink(missing_ok=True)
        except OSError:
            pass
        try:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
            lock_f.close()
        except OSError:
            pass
    return 0


def ensure_watchdog_running(
    griffin_root: Optional[Path] = None,
    *,
    state_path: Optional[Path] = None,
    interval: float = 5.0,
) -> Dict[str, Any]:
    """On-demand single-instance launch + heartbeat ping (non-blocking)."""
    if not is_plugin_enabled("gfl-griffin-integrity"):
        return {"ok": True, "launched": False, "reason": "INTEGRITY_PLUGIN_DISABLED"}
    root = Path(griffin_root or DEFAULT_GRIFFIN_ROOT).resolve()
    if not (root / "_meta/registry/active_index.json").is_file():
        return {"ok": True, "launched": False, "reason": "REGISTRY_NOT_INITIALIZED"}

    touch_heartbeat(root)
    st = watchdog_status(root, state_path=state_path)
    if st.get("running"):
        return {"ok": True, "launched": False, "already_running": True, "pid": st.get("pid")}

    cmd = [
        sys.executable or "/usr/bin/python3",
        str(Path(__file__).resolve()),
        "--root",
        str(root),
        "start",
        "--foreground",
        "--interval",
        str(interval),
    ]
    if state_path is not None:
        cmd.extend(["--state", str(state_path)])
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "launched": True, "pid": proc.pid}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="格里芬违建与唯一性监控进程（按需单实例）")
    p.add_argument("--root", type=Path, default=DEFAULT_GRIFFIN_ROOT)
    p.add_argument("--state", type=Path, default=None)
    sub = p.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("start", help="启动按需单实例守护进程")
    p_st.add_argument("--foreground", action="store_true", help="前台阻塞运行")
    p_st.add_argument("--interval", type=float, default=5.0)
    p_st.add_argument("--idle-seconds", type=int, default=None)

    sub.add_parser("stop", help="停止运行中的守护进程")
    sub.add_parser("status", help="查看运行状态")

    p_sc = sub.add_parser("scan-once", help="立即执行一次完整巡检与清理")
    p_sc.add_argument("--action", choices=["quarantine", "purge", "audit"], default=None)
    p_sc.add_argument("--quarantine-days", type=int, default=None)

    p_pe = sub.add_parser("purge-expired", help="清理超过保留期的隔离区目录")
    p_pe.add_argument("--days", type=int, default=7)

    args = p.parse_args(argv)
    if args.cmd == "start":
        if args.foreground:
            return run_daemon_loop(
                args.root,
                state_path=args.state,
                interval=args.interval,
                idle_seconds=args.idle_seconds,
            )
        # Spawn detached single-instance daemon
        touch_heartbeat(args.root)
        st = watchdog_status(args.root, state_path=args.state)
        if st.get("running"):
            print(json.dumps({"ok": True, "already_running": True, "pid": st.get("pid")}, ensure_ascii=False, indent=2))
            return 0
        cmd = [
            sys.executable or "/usr/bin/python3",
            str(Path(__file__).resolve()),
            "--root",
            str(args.root),
            "start",
            "--foreground",
            "--interval",
            str(args.interval),
        ]
        if args.state:
            cmd.extend(["--state", str(args.state)])
        if args.idle_seconds is not None:
            cmd.extend(["--idle-seconds", str(args.idle_seconds)])
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        print(json.dumps({"ok": True, "started": True, "pid": proc.pid}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "stop":
        res = stop_watchdog(args.root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "status":
        res = watchdog_status(args.root, state_path=args.state)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "scan-once":
        res = scan_once(
            args.root,
            state_path=args.state,
            action=args.action,
            quarantine_days=args.quarantine_days,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("violation_count", 0) == 0 else 1
    if args.cmd == "purge-expired":
        purged = purge_expired_quarantine(args.root, quarantine_days=args.days)
        print(json.dumps({"ok": True, "purged_batches": purged}, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
