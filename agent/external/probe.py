"""Checking and installing an engine from the console.

Both run as background jobs the console polls: starting an agent the first
time, or installing its adapter, can take a minute or more.

Checks stop after ACP initialization and optional auth/status. They never
create a session or send a prompt. A ready adapter may still fail inference.

Installing only ever runs the fixed command of a preset, never one taken
from the request.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Dict, Mapping, Optional

from common.log import logger

from agent.external.acp import AUTH_REQUIRED, AcpError
from agent.external.spec import get_preset, parse_spec

NOT_INSTALLED = "not_installed"
NEEDS_LOGIN = "needs_login"
READY = "ready"
UNVERIFIED = "unverified"
ERROR = "error"

INSTALL_TIMEOUT = 600.0
_JOB_TTL = 3600.0
_OUTPUT_CHARS = 4000

_jobs: Dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _missing_program(spec) -> Optional[str]:
    """The program a check would have to start but cannot find, if any.

    A preset run through ``npx`` is reported missing too: it would download
    the adapter on first use, which is what installing does up front.
    """
    exe = spec.command[0] if spec.command else ""
    preset = get_preset(spec.preset)
    primary = (preset.get("command") or [""])[0]
    if preset and exe != primary and not shutil.which(primary):
        return primary
    return None if shutil.which(exe) else exe


def _readable(message: str):
    """An API error a program passed on as raw JSON, often nested one in
    another, as its innermost message and HTTP code (0 when none)."""
    text, code = message, 0
    decoder = json.JSONDecoder()
    while "{" in text:
        try:
            data, _ = decoder.raw_decode(text, text.index("{"))
        except ValueError:
            break
        error = data.get("error", data) if isinstance(data, dict) else None
        if not isinstance(error, dict) or not isinstance(error.get("message"), str):
            break
        if isinstance(error.get("code"), int):
            code = error["code"]
        text = error["message"]
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if lines and lines[0].startswith("Codex process has exited"):
        # The adapter puts the actionable Node error below the stack location.
        reason = next((line for line in lines[1:] if line.startswith("Error:")), "")
        if reason:
            return reason[:300], code
    text = (lines[0] if lines else message.strip())[:300]
    return (f"{text} (HTTP {code})" if code else text), code


def _failure(spec, status: str, message: str, agent_info) -> dict:
    """A failed check; a sign-in problem carries how to sign the engine in."""
    message, code = _readable(message)
    detail = {"status": status, "message": message, "agent": agent_info}
    if (status == NEEDS_LOGIN or code in (401, 403)) and spec.preset:
        preset = get_preset(spec.preset)
        detail.update(
            login=preset.get("login", ""),
            env_keys=list(preset.get("env_keys") or []),
            sign_in=preset.get("sign_in", ""),
        )
    return detail


def _check_app_server(spec):
    """Read login state using the same CLI and environment as isolated inference."""
    from agent.external.codex import app_server

    started = time.monotonic()
    try:
        with app_server(spec) as server:
            info = server.request("account/read", {"refreshToken": False}, timeout=10)
        if info.get("account") or info.get("requiresOpenaiAuth") is False:
            status = READY
        elif "account" in info and info.get("requiresOpenaiAuth"):
            return _failure(spec, NEEDS_LOGIN, "not signed in", None)
        else:
            status = UNVERIFIED
        return {"status": status, "seconds": round(time.monotonic() - started, 1)}
    except FileNotFoundError:
        return {"status": NOT_INSTALLED, "program": "codex", "installable": bool(shutil.which("npm"))}
    except Exception as exc:
        return _failure(spec, ERROR, str(exc), None)


def check(engine: Mapping, agent_id: str = "probe") -> dict:
    """What state ``engine`` is in; one of the status constants plus detail."""
    from agent.external.session import ExternalSession
    from agent.external.transport import child_env, protected_paths
    from agent.permission import READ_ONLY

    raw = dict(engine)
    raw.setdefault("id", agent_id)
    spec = parse_spec(raw)
    if spec is None:
        return {"status": ERROR, "message": "the engine settings are incomplete"}
    from agent.external import codex_tool_mode

    if spec.preset == "codex" and codex_tool_mode() == "cowagent":
        return _check_app_server(spec)
    missing = _missing_program(spec)
    if missing:
        preset = get_preset(spec.preset)
        fallback = list(preset.get("fallback") or [])
        return {
            "status": NOT_INSTALLED,
            "program": missing,
            "installable": bool(preset.get("install")) and bool(shutil.which("npm")),
            "npm": bool(shutil.which("npm")),
            # Still usable: fetched on first use, which makes that start slow.
            "fallback": bool(fallback) and bool(shutil.which(fallback[0])),
        }

    env, protected = child_env(spec), protected_paths()
    cwd = tempfile.mkdtemp(prefix="cow-engine-check-")
    session = ExternalSession(spec, READ_ONLY, cwd, env, protected)
    started = time.monotonic()
    try:
        state = session.probe_auth()
        if state == "unauthenticated":
            return _failure(spec, NEEDS_LOGIN, "not signed in", session.agent_info)
        return {
            "status": READY if state in ("authenticated", "not_required") else UNVERIFIED,
            "agent": session.agent_info,
            "seconds": round(time.monotonic() - started, 1),
        }
    except AcpError as e:
        message = str(e).lower()
        needs_login = e.code == AUTH_REQUIRED or "not signed in" in message or "authentication required" in message
        return _failure(spec, NEEDS_LOGIN if needs_login else ERROR, str(e), session.agent_info)
    except Exception as e:
        return _failure(spec, ERROR, str(e), None)
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


def _usage_windows(limits: dict) -> list:
    """Expose only the Codex plan windows, never the account or billing payload."""
    by_id = limits.get("rateLimitsByLimitId")
    rates = by_id.get("codex") if isinstance(by_id, dict) else None
    if not isinstance(rates, dict):
        rates = limits.get("rateLimits")
    if not isinstance(rates, dict):
        return []
    windows = []
    for name in ("primary", "secondary"):
        window = rates.get(name)
        if not isinstance(window, dict):
            continue
        used = window.get("usedPercent")
        if not isinstance(used, (int, float)) or isinstance(used, bool) or used < 0:
            continue
        if isinstance(used, float) and not math.isfinite(used):
            continue
        minutes = window.get("windowDurationMins")
        reset = window.get("resetsAt")
        windows.append(
            {
                "remaining": round(max(0, 100 - used), 2),
                "minutes": minutes if type(minutes) is int and minutes > 0 else None,
                "resets_at": reset if type(reset) is int and reset > 0 else None,
            }
        )
    return windows


def codex_usage() -> dict:
    """Read plan and remaining limits for the local Codex SDK."""
    from agent.external.codex import account_server

    result = {"status": ERROR, "plan": "", "windows": []}
    try:
        with account_server() as conn:
            info = conn.request("account/read", {"refreshToken": False}, timeout=10)
            if not isinstance(info, dict) or "account" not in info:
                return result
            account = info["account"]
            if not account:
                return {"status": NEEDS_LOGIN if info.get("requiresOpenaiAuth") else "unsupported"}
            if not isinstance(account, dict) or account.get("type") != "chatgpt":
                return {"status": "unsupported"}
            plan = account.get("planType")
            if isinstance(plan, str) and plan != "unknown":
                result["plan"] = plan
            limits = conn.request("account/rateLimits/read", {}, timeout=15)
            if isinstance(limits, dict):
                result["windows"] = _usage_windows(limits)
                if result["windows"]:
                    result["status"] = READY
    except FileNotFoundError:
        return {"status": NOT_INSTALLED}
    except (AcpError, TimeoutError, OSError) as exc:
        # Keep a known plan on a quota timeout. CLI errors may contain private data.
        logger.debug(f"[ExternalAgent] Codex usage unavailable: {type(exc).__name__}")
    return result


def install(preset_name: str) -> dict:
    """Run a preset's install command and report how it went."""
    preset = get_preset(preset_name)
    argv = list(preset.get("install") or [])
    if not argv:
        return {"status": ERROR, "message": f"no installer for '{preset_name}'"}
    exe = shutil.which(argv[0])
    if exe is None:
        return {"status": ERROR, "message": f"'{argv[0]}' was not found; install Node.js first"}
    try:
        proc = subprocess.run(
            [exe, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env=dict(os.environ),
        )
    except subprocess.TimeoutExpired:
        return {"status": ERROR, "message": f"install did not finish within {int(INSTALL_TIMEOUT)}s"}
    except OSError as e:
        return {"status": ERROR, "message": str(e)}
    output = ((proc.stdout or "") + (proc.stderr or ""))[-_OUTPUT_CHARS:]
    if proc.returncode != 0:
        return {"status": ERROR, "message": f"install exited with {proc.returncode}", "output": output}
    return {"status": "installed", "output": output}


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def _prune(now: float) -> None:
    for job_id in [k for k, j in _jobs.items() if j.get("finished") and now - j["finished"] > _JOB_TTL]:
        _jobs.pop(job_id, None)


def start(kind: str, key: str, work) -> dict:
    """Run ``work`` in the background; a job of the same kind and key already
    running is returned instead of starting a second one."""
    now = time.time()
    with _jobs_lock:
        _prune(now)
        for job in _jobs.values():
            if job["kind"] == kind and job["key"] == key and job["state"] == "running":
                return dict(job)
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "key": key,
            "state": "running",
            "started": now,
            "finished": 0,
            "result": None,
        }
        _jobs[job["id"]] = job

    def run():
        try:
            result = work()
        except Exception as e:
            logger.warning(f"[ExternalAgent] {kind} job failed: {e}")
            result = {"status": ERROR, "message": str(e)}
        with _jobs_lock:
            job.update(state="done", result=result, finished=time.time())

    threading.Thread(target=run, name=f"engine-{kind}", daemon=True).start()
    return dict(job)


def job(job_id: str) -> Optional[dict]:
    with _jobs_lock:
        found = _jobs.get(job_id)
        return dict(found) if found else None


def _check_key(engine: Mapping, agent_id: str) -> str:
    # The read-only probe doesn't use the Agent's persona, memory or permission
    # ceiling. Share it across identical Codex connections, including the SDK page.
    if engine.get("preset") == "codex" and not engine.get("command"):
        agent_id = ""
        engine = {k: engine[k] for k in ("preset", "env", "args", "mode") if engine.get(k)}
    if engine.get("preset") == "codex":
        from agent.external import codex_tool_mode

        engine = {**engine, "tool_mode": codex_tool_mode()}
    # Job responses must never contain the environment's credentials.
    settings = json.dumps(dict(engine), sort_keys=True, default=str)
    return f"{agent_id}|{hashlib.sha256(settings.encode()).hexdigest()}"


def start_check(engine: Mapping, agent_id: str = "") -> dict:
    key = _check_key(engine, agent_id)
    return start("check", key, lambda: check(engine, agent_id or "probe"))


def check_codex_agents(profiles) -> None:
    """Called once on service startup or after a successful Agent creation."""
    seen = set()
    for profile in profiles:
        engine = profile.engine or {}
        if not profile.enabled or engine.get("preset") != "codex" or engine.get("command"):
            continue
        key = _check_key(engine, profile.id)
        if key not in seen:
            seen.add(key)
            start_check(engine, profile.id)


def current_checks(profiles) -> dict:
    """Return existing jobs only. A roster refresh must never send a prompt."""
    keys = {"sdk:codex": _check_key({"preset": "codex"}, "")}
    for profile in profiles:
        if profile.engine:
            keys[profile.id] = _check_key(profile.engine, profile.id)
    with _jobs_lock:
        latest = {j["key"]: j for j in _jobs.values() if j["kind"] == "check"}
        checks = {}
        for name, key in keys.items():
            entry = latest.get(key)
            if entry:
                checks[name] = {"id": entry["id"], "state": entry["state"], "result": dict(entry["result"] or {})}
        return checks


def start_install(preset_name: str) -> dict:
    if not get_preset(preset_name).get("install"):
        raise ValueError(f"no installer for '{preset_name}'")

    def work():
        result = install(preset_name)
        if result.get("status") == "installed":
            from agent.external import spec as spec_module

            spec_module.clear_cache()
        return result

    return start("install", preset_name, work)
