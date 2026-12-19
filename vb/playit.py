"""playit.gg integration: permanent public UDP address for the Valheim server.

Same approach the playit agent uses, driven from the app (stdlib only):

1. Link once: generate a claim code, open playit.gg/claim/<code> in the browser,
   poll /claim/setup until approved and exchange the code for the agent secret.
2. Run: start the headless signed playitd agent as a hidden child process.
3. Tunnel: ask the API for a "valheim" UDP tunnel pointing at 127.0.0.1:<port>;
   the returned display_address is the public address friends join with.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import store

PLAYIT_API = "https://api.playit.gg"
CLIENT_VERSION = "valheimbench-playit 1.0"
AGENTS_URL = "https://playit.gg/account/agents"

PLAYIT_AGENT_VERSION = "v2.1.1"
PLAYIT_AGENT_ASSETS = {
    "playitd-windows-x86_64-signed.exe": (
        7911008,
        "7b39d362b045b929e93c52a389172bfc0f323c4e0578255854391a9478d0b636",
    ),
    "playitd-windows-x86-signed.exe": (
        6021728,
        "958bd822893f122de645c238a2e0fffa9917ab276f2df18e443b6ea4d28b206c",
    ),
}

TUNNEL_TYPE = "valheim"
TUNNEL_PORT_TYPE = "udp"
TUNNEL_PORT_COUNT = 1
TUNNEL_NAME_PREFIX = "ValheimBench"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PlayitError(Exception):
    """A playit API/agent failure. `code` is playit's error name."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code


# ------------------------------------------------------------------ HTTP API

def _http_post(url: str, payload: dict, headers: dict, timeout: float) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read()
        except Exception:
            raw = b""
    try:
        body = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    except ValueError:
        body = None
    return status, body if isinstance(body, dict) else {}


def api_call(path: str, body: dict | None = None, secret: str | None = None, timeout: float = 15):
    headers = {"Content-Type": "application/json", "User-Agent": CLIENT_VERSION}
    if secret:
        headers["Authorization"] = f"Agent-Key {secret.strip()}"
    try:
        status, payload = _http_post(PLAYIT_API + path, body or {}, headers, timeout)
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        raise PlayitError("NetworkError", f"Could not reach playit.gg: {exc}") from exc
    if status == 429:
        raise PlayitError("TooManyRequests", "playit.gg rate limit — retry shortly.")
    if not payload:
        raise PlayitError("BadResponse", f"HTTP {status} from playit.gg")
    st = payload.get("status")
    data = payload.get("data")
    if st == "success":
        return data
    if st == "fail":
        code = data if isinstance(data, str) else str(data)
        raise PlayitError(code, code)
    if isinstance(data, dict):
        raise PlayitError(data.get("message") or data.get("type") or "ApiError", str(data))
    raise PlayitError("ApiError", str(payload))


# ------------------------------------------------------------------ claim flow

def generate_claim_code() -> str:
    return secrets.token_hex(5)


def claim_url(code: str) -> str:
    return f"https://playit.gg/claim/{code}"


def claim_setup(code: str):
    """Returns WaitingForUserVisit, WaitingForUser, UserAccepted or UserRejected."""
    return api_call("/claim/setup", {"code": code, "agent_type": "self-managed", "version": CLIENT_VERSION})


def claim_exchange(code: str) -> str:
    return api_call("/claim/exchange", {"code": code})["secret_key"]


def register_claim(code: str, attempts: int = 3, interval: float = 1.0) -> str:
    """Registers the claim with playit.gg before the browser page opens.

    playit.gg/claim/<code> shows "Agent is offline" until /claim/setup has
    been called for that code. Calling it first means the page opens on the
    approve screen instead of that dead state.
    """
    last: PlayitError | None = None
    for i in range(max(1, attempts)):
        try:
            return claim_setup(code)
        except PlayitError as exc:
            last = exc
            if exc.code not in ("NetworkError", "TooManyRequests"):
                raise
            if i + 1 < attempts:
                time.sleep(interval)
    assert last is not None
    raise last


def wait_for_claim(code: str, should_cancel=None, timeout: float = 900, interval: float = 1.0) -> str:
    deadline = time.monotonic() + timeout
    started = time.monotonic()
    while time.monotonic() < deadline:
        if should_cancel and should_cancel():
            raise PlayitError("Cancelled")
        try:
            status = claim_setup(code)
        except PlayitError as exc:
            if exc.code not in ("NetworkError", "TooManyRequests"):
                raise
            status = None
        if status == "UserAccepted":
            return claim_exchange(code)
        if status == "UserRejected":
            raise PlayitError("UserRejected", "The link was rejected on playit.gg.")
        # Snappy at the start (the page is open and the user is clicking),
        # then settle down to the normal interval.
        fast = time.monotonic() - started < 15.0
        time.sleep(min(0.5, interval) if fast else interval)
    raise PlayitError("Timeout", "The playit.gg link was not approved in time.")


# ------------------------------------------------------------------ secret storage

def playit_dir() -> Path:
    return store.DATA_DIR / "playit"


def secret_path() -> Path:
    return playit_dir() / "agent.secret"


def load_secret() -> str | None:
    try:
        val = secret_path().read_text(encoding="utf-8").strip()
        return val or None
    except OSError:
        return None


def save_secret(secret: str) -> None:
    p = secret_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(secret.strip(), encoding="utf-8")
    os.replace(str(tmp), str(p))


def delete_secret() -> None:
    try:
        secret_path().unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ tunnels

def get_run_data(secret: str) -> dict:
    return api_call("/v1/agents/rundata", secret=secret) or {}


def _config_value(tunnel: dict, name: str):
    for field in (tunnel.get("agent_config") or {}).get("fields") or []:
        if field.get("name") == name:
            return field.get("value")
    return None


def find_tunnel(run_data: dict, local_port, tunnel_type: str = TUNNEL_TYPE):
    port = str(local_port)
    for t in run_data.get("tunnels") or []:
        if t.get("tunnel_type") == tunnel_type and str(_config_value(t, "local_port")) == port:
            return t
    return None


def tunnel_name(local_port) -> str:
    return f"{TUNNEL_NAME_PREFIX} {local_port}"[:30]


def create_tunnel(secret: str, local_port: int, agent_id, tunnel_type: str = TUNNEL_TYPE,
                  name: str | None = None, port_count: int = TUNNEL_PORT_COUNT,
                  port_type: str = TUNNEL_PORT_TYPE):
    body = {
        "name": (name or tunnel_name(local_port))[:30],
        "tunnel_type": tunnel_type,
        "port_type": port_type,
        "port_count": int(port_count),
        "origin": {
            "type": "agent",
            "data": {"agent_id": agent_id, "local_ip": "127.0.0.1", "local_port": int(local_port)},
        },
        "enabled": True,
        "alloc": None,
        "firewall_id": None,
        "proxy_protocol": None,
    }
    result = api_call("/tunnels/create", body, secret=secret)
    return result.get("id") if isinstance(result, dict) else result


_TRANSIENT = ("NetworkError", "TooManyRequests", "BadResponse")


def ensure_tunnel(secret: str, local_port: int, tunnel_type: str = TUNNEL_TYPE, name: str | None = None,
                  should_cancel=None, timeout: float = 90, interval: float = 3.0) -> dict:
    """Returns the active tunnel for local_port, creating it if needed and
    waiting until playit allocates its public address. The agent must be running.

    Transient network/rate-limit/gateway errors are retried until the deadline."""
    name = name or tunnel_name(local_port)
    created = False
    deadline = time.monotonic() + timeout
    while True:
        if should_cancel and should_cancel():
            raise PlayitError("Cancelled")
        transient: PlayitError | None = None
        try:
            run_data = get_run_data(secret)
        except PlayitError as exc:
            if exc.code not in _TRANSIENT:
                raise
            run_data = None
            transient = exc
        if run_data is not None:
            tunnel = find_tunnel(run_data, local_port, tunnel_type)
            if tunnel:
                if tunnel.get("disabled_reason"):
                    raise PlayitError("TunnelDisabled", str(tunnel["disabled_reason"]))
                return tunnel
            if not created and any(
                p.get("tunnel_type") == tunnel_type and p.get("name") == name
                for p in run_data.get("pending") or []
            ):
                created = True
            if not created:
                last_err: PlayitError | None = None
                for pc in (TUNNEL_PORT_COUNT, 3, 1):
                    try:
                        create_tunnel(secret, local_port, run_data.get("agent_id"),
                                      tunnel_type=tunnel_type, name=name, port_count=pc)
                        created = True
                        last_err = None
                        break
                    except PlayitError as exc:
                        last_err = exc
                        if exc.code in _TRANSIENT or exc.code == "AgentVersionTooOld":
                            break
                if created:
                    continue
                if last_err and last_err.code not in _TRANSIENT and last_err.code != "AgentVersionTooOld":
                    raise last_err
                if last_err and last_err.code in _TRANSIENT:
                    transient = last_err
        if time.monotonic() >= deadline:
            if transient is not None:
                raise transient
            raise PlayitError("Timeout", "playit.gg did not allocate a public address in time.")
        time.sleep(interval)


def account_notices(run_data: dict) -> list[str]:
    return [
        n.get("message")
        for n in (run_data.get("notices") or [])
        if n.get("message") and n.get("priority") in ("Critical", "High")
    ]


# ------------------------------------------------------------------ agent binary

def agent_dir() -> Path:
    return playit_dir() / "bin"


def agent_log_path() -> Path:
    return playit_dir() / "playitd.log"


def pick_agent_asset() -> str | None:
    if sys.platform != "win32":
        return None
    machine = platform.machine().lower()
    is_64 = machine in ("amd64", "x86_64", "arm64", "aarch64")
    return "playitd-windows-x86_64-signed.exe" if is_64 else "playitd-windows-x86-signed.exe"


def verify_binary(path: Path, expected_size: int, expected_sha256: str) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != expected_size:
            return False
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == expected_sha256
    except OSError:
        return False


def get_agent_path(log=None, should_cancel=None, attempts: int = 3) -> str:
    """Path to the verified playitd binary, downloading it (~8 MB) if needed."""
    log = log or (lambda _m: None)
    asset = pick_agent_asset()
    if not asset:
        raise PlayitError("UnsupportedPlatform", "playit.gg is not available on this OS.")
    expected_size, expected_sha256 = PLAYIT_AGENT_ASSETS[asset]
    target = agent_dir() / "playitd.exe"
    if verify_binary(target, expected_size, expected_sha256):
        return str(target)
    agent_dir().mkdir(parents=True, exist_ok=True)
    url = f"https://github.com/playit-cloud/playit-agent/releases/download/{PLAYIT_AGENT_VERSION}/{asset}"
    part = target.with_name(target.name + ".part")
    last_exc: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        suffix = f" (attempt {attempt}/{attempts})" if attempt > 1 else ""
        log(f"[playit] Downloading playit.gg agent (~{expected_size / 1048576:.0f} MB)…{suffix}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ValheimBench/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
                got = 0
                last_pct = -10
                while True:
                    if should_cancel and should_cancel():
                        raise PlayitError("Cancelled")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    pct = int(got * 100 / expected_size)
                    if pct >= last_pct + 25:
                        last_pct = pct
                        log(f"[playit] Downloading agent… {min(pct, 100)}%")
            if got != expected_size:
                raise OSError(f"incomplete download ({got}/{expected_size} bytes)")
            if not verify_binary(part, expected_size, expected_sha256):
                raise PlayitError("ChecksumMismatch", "The playit.gg agent download failed verification.")
            os.replace(str(part), str(target))
            return str(target)
        except PlayitError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < attempts:
                log(f"[playit] Agent download failed ({exc}) — retrying…")
                time.sleep(2.0)
        finally:
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                pass
    raise PlayitError("DownloadFailed", f"Could not download the playit.gg agent: {last_exc}") from last_exc


def agent_command(agent_path: str, socket_name: str = "valheim-bench-playitd") -> list[str]:
    base = playit_dir()
    base.mkdir(parents=True, exist_ok=True)
    return [
        agent_path,
        "--secret-path", str(secret_path()),
        "--socket-path", rf"\\.\pipe\{socket_name}",
        "--log-path", str(agent_log_path()),
    ]


def spawn_agent(agent_path: str, socket_name: str = "valheim-bench-playitd") -> subprocess.Popen:
    base = playit_dir()
    base.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(
        agent_command(agent_path, socket_name),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )


_FATAL_AGENT_ERRORS = {"AgentDisabledOverLimit": "AgentOverLimit"}


def agent_fatal_error(since: float) -> str | None:
    """Error code if the agent logged a fatal error after `since` (epoch secs)."""
    try:
        with open(agent_log_path(), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(text.splitlines()):
        stamp = line.split(" ", 1)[0]
        try:
            ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if ts < since:
            break
        for marker, code in _FATAL_AGENT_ERRORS.items():
            if marker in line:
                return code
    return None
