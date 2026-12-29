"""Shared Codex App Server startup and session-free account operations."""

import shutil
import tempfile
import time
from contextlib import contextmanager
from queue import Empty, Queue
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from agent.external.acp import AcpConnection, AcpError
from agent.external.spec import parse_spec


def account_server(on_notification=None):
    """Use the SDK's environment and CLI for both sign-in and quota checks."""
    return app_server(parse_spec({"id": "account", "preset": "codex"}), on_notification)


@contextmanager
def app_server(spec, on_notification=None, on_request=None, cancel_event=None):
    """Only inference needs the experimental isolated dynamic tools protocol."""
    from agent.external.session import _local_codex
    from agent.external.transport import child_env

    env = child_env(spec)
    cli = env.get("CODEX_PATH") or _local_codex()
    if cli:
        argv = [cli]
    else:
        adapter = shutil.which("codex-acp")
        if not adapter:
            raise FileNotFoundError("Codex CLI not found.")
        argv = [adapter, "cli"]

    cwd = tempfile.mkdtemp(prefix="cow-codex-")
    conn = AcpConnection(
        [*argv, "app-server", "--listen", "stdio://"],
        cwd=cwd,
        env=env,
        label="codex-app-server",
        cancel_event=cancel_event,
        on_request=on_request,
        on_notification=on_notification,
    )
    try:
        conn.start()
        params: dict = {"clientInfo": {"name": "cowagent", "version": "1.0"}}
        if on_request:
            params["capabilities"] = {"experimentalApi": True}
        conn.request("initialize", params, timeout=10)
        conn.notify("initialized", {})
        yield conn
    finally:
        conn.close()
        shutil.rmtree(cwd, ignore_errors=True)


class CodexSetup:
    """One device-code flow at a time. The UI rechecks SDK auth on success."""

    def __init__(self):
        self._lock = Lock()
        self._cancel = Event()
        self._state = {"phase": "idle"}

    def dispatch(self, action):
        with self._lock:
            phase = self._state["phase"]
            if action == "cancel" and phase in ("starting", "waiting"):
                self._cancel.set()
                self._state = {"phase": "canceling"}
            elif action == "login" and phase in ("idle", "error"):
                self._cancel.clear()
                self._state = {"phase": "starting"}
                Thread(target=self._run, daemon=True).start()
            return dict(self._state)

    def _run(self):
        try:
            state = {"phase": "idle", "signed_in": self._login()}
        except (AcpError, OSError, TimeoutError, ValueError) as exc:
            state = {"phase": "error", "message": str(exc)}
        except Exception:
            state = {"phase": "error", "message": "Unexpected Codex response. Check the CLI version and retry."}
        with self._lock:
            self._state = state

    def _login(self):
        completed: Queue = Queue()

        def receive(method, params):
            if method == "account/login/completed":
                completed.put(params)

        with account_server(receive) as server:
            if self._cancel.is_set():
                return False
            result = server.request("account/login/start", {"type": "chatgptDeviceCode"}, timeout=30)
            login_id = result["loginId"]
            url = result["verificationUrl"]
            destination = urlsplit(url)
            if destination.scheme != "https" or destination.netloc != "auth.openai.com":
                raise ValueError("Codex returned an unexpected authorization URL.")
            with self._lock:
                if not self._cancel.is_set():
                    self._state = {"phase": "waiting", "verification_url": url, "user_code": result["userCode"]}
            deadline = time.monotonic() + 15 * 60
            while not self._cancel.is_set():
                if time.monotonic() >= deadline:
                    raise TimeoutError("ChatGPT authorization timed out.")
                try:
                    params = completed.get(timeout=0.5)
                except Empty:
                    if not server.alive:
                        raise OSError("Codex exited before authorization finished.") from None
                    continue
                if params.get("loginId") != login_id:
                    continue
                if not params.get("success"):
                    raise ValueError(params.get("error") or "ChatGPT authorization failed.")
                return True
            server.request("account/login/cancel", {"loginId": login_id}, timeout=10)
            return False


engine_codex_setup = CodexSetup()
