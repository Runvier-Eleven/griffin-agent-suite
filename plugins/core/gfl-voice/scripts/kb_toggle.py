#!/usr/bin/env python3
"""CLI helper for gfl-voice settings and modular plugin capability status."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _resolve_core_dir() -> Path:
    env_dir = os.environ.get("GFL_CORE_DIR")
    if env_dir:
        return Path(env_dir)
    resolved = Path(__file__).resolve()
    for idx in (3, 4):
        if len(resolved.parents) > idx:
            cand = resolved.parents[idx] / "gfl_core"
            if cand.is_dir():
                return cand
    return Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config")) / "gfl_core"


CORE_DIR = _resolve_core_dir()
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from capability import active_capabilities  # noqa: E402
from state_store import load_state, save_state  # noqa: E402

STATE_PATH = Path(
    os.environ.get("GFL_VOICE_STATE")
    or (
        Path(os.environ.get("GFL_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
        / "plugins"
        / "gfl-voice"
        / "state.json"
    )
)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    session_id = None
    if "--session" in args:
        idx = args.index("--session")
        if idx + 1 >= len(args):
            print("错误: --session 需要指定 conversation_id", file=sys.stderr)
            return 2
        session_id = args[idx + 1].strip()
        args = args[:idx] + args[idx + 2 :]

    cmd = args[0].strip().lower() if args else "status"
    st = load_state(STATE_PATH)
    st.setdefault("session_chat_modes", {})
    st.setdefault("active_gchats", {})
    st.setdefault("active_facts", {})

    if cmd == "gchat":
        sub = args[1].strip().lower() if len(args) > 1 else "status"
        if sub in ("off", "close", "clear"):
            if session_id:
                st["active_gchats"].pop(session_id, None)
            else:
                st["active_gchats"] = {}
            save_state(st, STATE_PATH)
    elif cmd == "fact":
        sub = args[1].strip().lower() if len(args) > 1 else "status"
        if sub in ("off", "close", "clear"):
            if session_id:
                st["active_facts"].pop(session_id, None)
            else:
                st["active_facts"] = {}
            save_state(st, STATE_PATH)
    elif cmd == "chat":
        sub = args[1].strip().lower() if len(args) > 1 else "status"
        if sub in ("on", "true", "1", "enable"):
            if session_id:
                st["session_chat_modes"][session_id] = True
            else:
                st["chat_mode"] = True
            save_state(st, STATE_PATH)
        elif sub in ("off", "false", "0", "disable"):
            if session_id:
                st["session_chat_modes"][session_id] = False
            else:
                st["chat_mode"] = False
            save_state(st, STATE_PATH)
        elif sub == "clear" and session_id:
            st["session_chat_modes"].pop(session_id, None)
            save_state(st, STATE_PATH)
    elif cmd in ("on", "true", "1", "enable"):
        st["gpu_kb_mode"] = True
        save_state(st, STATE_PATH)
    elif cmd in ("off", "false", "0", "disable"):
        st["gpu_kb_mode"] = False
        save_state(st, STATE_PATH)

    eff_chat = (
        bool(st["session_chat_modes"][session_id])
        if session_id and session_id in st["session_chat_modes"]
        else bool(st.get("chat_mode", False))
    )
    print(
        json.dumps(
            {
                "active_modules": active_capabilities(),
                "chat_mode_default": bool(st.get("chat_mode", False)),
                "session_id": session_id,
                "effective_chat_mode": eff_chat,
                "gpu_kb_mode": bool(st.get("gpu_kb_mode", False)),
                "active_character": st.get("active_character"),
                "intensity": st.get("intensity"),
                "fact_default_rounds": st.get("fact_default_rounds", 3),
                "fact_max_rounds": st.get("fact_max_rounds", 8),
                "watchdog_action": st.get("watchdog_action", "quarantine"),
                "watchdog_quarantine_days": st.get("watchdog_quarantine_days", 7),
                "watchdog_idle_seconds": st.get("watchdog_idle_seconds", 600),
                "model_tiers": st.get("model_tiers", {}),
                "state_path": str(STATE_PATH),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
