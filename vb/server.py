"""Server lifecycle manager: launches valheim_server.exe, captures logs,
handles graceful stop / force kill / crash auto-restart, runs the SteamCMD
install + Online-Fix setup task and drives the playit.gg tunnel (stdlib only).
"""

from __future__ import annotations

import os
import shlex
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

from . import fixer, playit, steamcmd_tool, store

SERVER_EXE = fixer.SERVER_EXE
SCRIPT_NAME = "start_headless_server.bat"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BUSY = ("starting", "running", "stopping", "installing")

RUNNING_DELAY = 6.0
STEAM_WAIT = 60.0
STOP_SAVE_WAIT = 2.0
STOP_EXIT_WAIT = 14.0
RESTART_WINDOW = 600.0
RESTART_MAX = 5
DEDUPE_WINDOW = 2.5
BACKUPS_KEEP = 8
LOG_ROTATE_KEEP = 12
CONSOLE_MAX_BYTES = 2 * 1024 * 1024
AGENT_STARTUP_CHECK = 4.0
ONLINEFIX_DIALOG_WINDOW = 15.0
ONLINEFIX_DIALOG_POLL = 0.4
ONLINEFIX_RETRIES = 2
ONLINEFIX_RETRY_DELAY = 1.0
ONLINEFIX_ERROR_PREFIXES = (
    "Failed to load ",
    "Failed to open dlllist.txt",
    "Failed to find InitMethod",
    "Failed to get image of ",
    "Failed to get mono_",
)


class _SetupCancelled(Exception):
    pass


def _split_extra(text: str) -> list[str]:
    if not text:
        return []
    try:
        parts = shlex.split(text, posix=False)
    except ValueError:
        parts = text.split()
    out = []
    for p in parts:
        if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
            p = p[1:-1]
        if p:
            out.append(p)
    return out


def _build_env(profile: dict) -> dict:
    env = os.environ.copy()
    for line in (profile.get("env") or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k:
            env[k] = v.strip()
    return env


def build_server_command(profile: dict, savedir: Path, log_path: Path) -> list[str]:
    args = [
        "-nographics", "-batchmode",
        "-name", profile["serverName"],
        "-port", str(profile["port"]),
        "-world", profile["worldName"],
        "-password", profile["password"],
        "-public", "1" if profile.get("isPublic") else "0",
        "-savedir", str(savedir),
        "-logFile", str(log_path),
    ]
    if profile.get("crossplay"):
        args.append("-crossplay")
    args += _split_extra(profile.get("extraArgs") or "")
    return args


def mask_command(argv: list[str]) -> str:
    shown: list[str] = []
    hide_next = False
    for a in argv:
        if hide_next:
            shown.append("********")
            hide_next = False
        elif a == "-password":
            shown.append(a)
            hide_next = True
        else:
            shown.append(a)
    return subprocess.list2cmdline(shown)


def _onlinefix_dialog_error(pid: int) -> str:
    """Return the text of an Online-Fix loader error dialog owned by pid, if any."""
    if os.name != "nt" or not pid:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumProc, wintypes.LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL
        user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

        def text_of(hwnd) -> str:
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 2048:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.strip()

        def child_texts(hwnd) -> list[str]:
            out: list[str] = []

            def on_child(child, _lparam):
                text = text_of(child)
                if text:
                    out.append(text)
                return len(out) < 32

            user32.EnumChildWindows(hwnd, EnumProc(on_child), 0)
            return out

        found: list[str] = []

        def on_top(hwnd, _lparam):
            owner = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid or not user32.IsWindowVisible(hwnd):
                return True
            texts = [text_of(hwnd)] + child_texts(hwnd)
            hit = next((t for t in texts if t.startswith(ONLINEFIX_ERROR_PREFIXES)), "")
            if hit:
                parts = [t for t in texts if t and (t == hit or t.startswith("Error code"))]
                found.append(" — ".join(parts)[:400])
                return False
            return True

        user32.EnumWindows(EnumProc(on_top), 0)
        return found[0] if found else ""
    except Exception:
        return ""


# ------------------------------------------------------------------ start script
def start_script_path(profile: dict) -> Path:
    return Path(profile.get("serverDir") or store.DEFAULT_SERVER_DIR) / SCRIPT_NAME


def _bat_quote(value: str) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").replace("%", "%%")
    return '"' + text.replace('"', '\\"') + '"'


def _bat_token(value: str) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").replace("%", "%%")
    if not text or any(ch.isspace() or ch in '"&|<>^()' for ch in text):
        return '"' + text.replace('"', '\\"') + '"'
    return text


def render_start_script(profile: dict) -> str:
    """Steam-style start_headless_server.bat generated from the profile settings."""
    argv = [
        "valheim_server", "-nographics", "-batchmode",
        "-name", _bat_quote(profile.get("serverName") or "Valheim Server"),
        "-port", str(int(profile.get("port") or 2456)),
        "-world", _bat_quote(profile.get("worldName") or "Dedicated"),
        "-password", _bat_quote(profile.get("password") or ""),
        "-public", "1" if profile.get("isPublic") else "0",
    ]
    if profile.get("crossplay"):
        argv.append("-crossplay")
    argv += [_bat_token(tok) for tok in _split_extra(profile.get("extraArgs") or "")]
    argv += ["-savedir", _bat_quote(store.resolve_savedir(profile))]
    lines = [
        "@echo off",
        "set SteamAppId=892970",
        'cd /d "%~dp0"',
        "",
        'echo "Starting server PRESS CTRL-C to exit"',
        "",
        "REM Generated by ValheimBench from the saved server settings.",
        "REM The app launches the server itself from Settings and does not use this file.",
        "REM This script is only for starting the server manually.",
        "REM NOTE: Minimum password length is 5 characters; the password cannot be part of the world name.",
        " ".join(argv),
        "",
    ]
    return "\r\n".join(lines)


def read_start_script(profile: dict) -> str | None:
    """Return the current script text with normalized newlines, or None if missing."""
    path = start_script_path(profile)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    text = None
    for enc in ("utf-8", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_start_script(profile: dict, text: str) -> dict:
    """Write the script with CRLF line endings; keep the previous file as .bak."""
    path = start_script_path(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = str(text).replace("\r\n", "\n").replace("\r", "\n")
    if body and not body.endswith("\n"):
        body += "\n"
    payload = body.replace("\n", "\r\n").encode("utf-8")
    old = None
    if path.is_file():
        try:
            old = path.read_bytes()
        except OSError:
            old = None
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(str(tmp), str(path))
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    backup = ""
    if old is not None and old != payload:
        bak = path.with_name(path.name + ".bak")
        try:
            bak.write_bytes(old)
            backup = bak.name
        except OSError:
            backup = ""
    return {"path": str(path), "bytes": len(payload), "backup": backup}


def busy_ports(base_port: int, count: int = 3) -> list[int]:
    busy = []
    for p in range(base_port, base_port + count):
        if p > 65535:
            break
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("0.0.0.0", p))
        except OSError:
            busy.append(p)
        finally:
            s.close()
    return busy


class _Runtime:
    def __init__(self, pid: str):
        self.pid = pid
        self.status = "stopped"
        self.proc: subprocess.Popen | None = None
        self.steam_proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.exit_code: int | None = None
        self.stop_event = threading.Event()
        self.stop_requested = False
        self.kill_requested = False
        self.restart_after_stop = False
        self.restart_times: list[float] = []
        self.task: dict | None = None
        self.install_cancel: threading.Event | None = None
        self.tunnel = {"status": "off", "address": "", "error": ""}
        self.tunnel_gen = 0
        self.recent: dict[str, tuple[str, float]] = {}
        self.worker: threading.Thread | None = None
        self.task_thread: threading.Thread | None = None


class Manager:
    """Thread-safe controller. `emit(event_dict)` is called from worker threads."""

    def __init__(self, emit):
        self._emit_fn = emit
        self._lock = threading.RLock()
        self._runtimes: dict[str, _Runtime] = {}
        self._closing = False
        self.require_steam = os.environ.get("VALHEIMBENCH_SKIP_STEAM", "") != "1"
        self._console_lock = threading.Lock()
        self._stdin_lock = threading.Lock()
        self._open_url = webbrowser.open
        # playit
        self._agent_lock = threading.RLock()
        self._agent_proc: subprocess.Popen | None = None
        self._agent_started_at = 0.0
        self._link_lock = threading.RLock()
        self._link = {"cancel": None, "code": None, "url": None}

    # ------------------------------------------------------------ plumbing
    def _emit(self, event: dict) -> None:
        try:
            self._emit_fn(event)
        except Exception:
            pass

    def _rt(self, pid: str) -> _Runtime:
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                rt = _Runtime(pid)
                self._runtimes[pid] = rt
            return rt

    def _publish_log(self, pid: str, stream: str, line: str) -> None:
        line = str(line).rstrip()
        if not line:
            return
        now = time.time()
        self._emit({"type": "log", "profileId": pid, "ts": now, "stream": stream, "line": line})
        try:
            logs = store.logs_dir(pid)
            logs.mkdir(parents=True, exist_ok=True)
            p = logs / "console.log"
            try:
                if p.exists() and p.stat().st_size > CONSOLE_MAX_BYTES:
                    old = logs / "console.1.log"
                    if old.exists():
                        old.unlink()
                    os.replace(str(p), str(old))
            except OSError:
                pass
            stamp = time.strftime("%H:%M:%S", time.localtime(now))
            with self._console_lock:
                with open(p, "a", encoding="utf-8", errors="replace") as f:
                    f.write(f"[{stamp}] [{stream}] {line}\n")
        except OSError:
            pass

    def _setup_log(self, pid: str, message: str) -> None:
        text = str(message)
        stream = "sys"
        for prefix, name in (("[fix]", "fix"), ("[steamcmd]", "steam"), ("[playit]", "playit"), ("[steam]", "steam")):
            if text.startswith(prefix):
                stream = name
                break
        self._publish_log(pid, stream, text)

    def _broadcast_log(self, stream: str, message: str) -> None:
        ids = {p["id"] for p in store.list_profiles()} | set(self._runtimes.keys())
        for pid in ids:
            self._publish_log(pid, stream, message)

    def _emit_toast(self, level: str, message: str) -> None:
        self._emit({"type": "toast", "level": level, "message": message})

    def _emit_state(self, pid: str) -> None:
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                return
            ev = {
                "type": "state",
                "profileId": pid,
                "status": rt.status,
                "pid": rt.proc.pid if rt.proc is not None else None,
                "startedAt": rt.started_at,
                "exitCode": rt.exit_code,
                "task": dict(rt.task) if rt.task else None,
            }
        self._emit(ev)

    def _set_task(self, pid: str, label: str, detail: str = "") -> None:
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None or not rt.task:
                return
            rt.task = {"kind": rt.task.get("kind") or "setup", "label": label, "detail": detail}
        self._emit_state(pid)

    def snapshot(self, pid: str) -> dict:
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                return {"status": "stopped", "pid": None, "startedAt": 0.0, "exitCode": None, "task": None, "busy": False}
            return {
                "status": rt.status,
                "pid": rt.proc.pid if rt.proc is not None else None,
                "startedAt": rt.started_at,
                "exitCode": rt.exit_code,
                "task": dict(rt.task) if rt.task else None,
                "busy": rt.worker is not None,
            }

    def status(self, pid: str) -> str:
        with self._lock:
            rt = self._runtimes.get(pid)
            return rt.status if rt else "stopped"

    # ------------------------------------------------------------ output dedupe
    def _emit_process_line(self, rt: _Runtime, source: str, line: str) -> None:
        key = line.strip()
        if not key:
            return
        now = time.monotonic()
        recent = rt.recent
        prev = recent.get(key)
        if prev is not None and prev[0] != source and now - prev[1] < DEDUPE_WINDOW:
            return
        recent[key] = (source, now)
        if len(recent) > 800:
            cutoff = now - DEDUPE_WINDOW
            recent = {k: v for k, v in recent.items() if v[1] >= cutoff}
            if len(recent) > 1500:
                recent.clear()
            rt.recent = recent
        self._publish_log(rt.pid, "err" if source == "err" else "out", line)

    def _pipe_reader(self, rt: _Runtime, pipe, stream: str) -> None:
        try:
            for raw in iter(pipe.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.strip():
                    self._emit_process_line(rt, stream, line)
        except (OSError, ValueError):
            pass

    def _tail_worker(self, rt: _Runtime, path: Path, stop_evt: threading.Event) -> None:
        offset = 0
        buf = b""
        while True:
            try:
                if path.exists():
                    with open(path, "rb") as f:
                        f.seek(offset)
                        data = f.read()
                        offset = f.tell()
                    if data:
                        buf += data
                        while True:
                            idx = buf.find(b"\n")
                            if idx < 0:
                                break
                            raw, buf = buf[:idx], buf[idx + 1:]
                            line = raw.decode("utf-8", errors="replace").rstrip("\r")
                            if line.strip():
                                self._emit_process_line(rt, "file", line)
            except OSError:
                pass
            if stop_evt.is_set():
                break
            stop_evt.wait(0.25)
        if buf.strip():
            self._emit_process_line(rt, "file", buf.decode("utf-8", errors="replace").rstrip("\r"))

    # ------------------------------------------------------------ start / stop
    def start(self, pid: str) -> bool:
        with self._lock:
            rt = self._rt(pid)
            if rt.status in BUSY or rt.worker is not None:
                return False
            if rt.task is not None:
                self._emit_toast("error", "Setup is running — wait for it to finish first.")
                return False
            profile = store.get(pid)
            if not profile:
                self._emit_toast("error", "That server profile no longer exists.")
                return False
            errors = store.validate_for_start(profile)
            if errors:
                for e in errors:
                    self._publish_log(pid, "err", "[bench] " + e)
                self._emit_toast("error", errors[0])
                return False
            busy = busy_ports(profile["port"])
            if busy:
                msg = f"UDP port {busy[0]} is already in use — close the program using it or change the port in Settings."
                self._publish_log(pid, "err", "[bench] " + msg)
                self._emit_toast("error", msg)
                return False
            rt.stop_event.clear()
            rt.stop_requested = False
            rt.kill_requested = False
            rt.restart_after_stop = False
            rt.exit_code = None
            rt.last_problem = ""
            rt.recent = {}
            rt.started_at = 0.0
            rt.tunnel = {"status": "off", "address": profile.get("tunnelAddress") or "", "error": ""}
            rt.tunnel_gen += 1
            rt.status = "starting"
            th = threading.Thread(target=self._run_instance, args=(pid,), name=f"server-{pid}", daemon=True)
            rt.worker = th
            self._emit_state(pid)
            self._emit_tunnel(pid)
        th.start()
        return True

    def _stop_internal(self, pid: str, force: bool = False) -> None:
        spawn_force = None
        spawn_grace = None
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                return
            if force:
                rt.restart_after_stop = False
                rt.kill_requested = True
            rt.stop_requested = True
            rt.stop_event.set()
            proc = rt.proc
            if proc is None or proc.poll() is not None:
                if rt.worker is None and rt.status in ("crashed", "stopping", "installing"):
                    rt.status = "stopped" if rt.status != "installing" else "installing"
                    self._emit_state(pid)
                elif rt.worker is not None and rt.status != "installing":
                    rt.status = "stopping"
                    self._emit_state(pid)
                return
            if force:
                rt.status = "stopping"
                self._emit_state(pid)
                spawn_force = (pid, proc)
            elif rt.status != "stopping":
                rt.status = "stopping"
                self._emit_state(pid)
                spawn_grace = (pid, proc)
        if spawn_force:
            threading.Thread(target=self._force_kill_proc, args=spawn_force, daemon=True).start()
        if spawn_grace:
            threading.Thread(target=self._graceful_stop, args=spawn_grace, daemon=True).start()

    def stop(self, pid: str) -> None:
        self._stop_internal(pid, force=False)

    def kill(self, pid: str) -> None:
        self._stop_internal(pid, force=True)

    def restart(self, pid: str) -> bool:
        with self._lock:
            rt = self._rt(pid)
            if rt.task is not None:
                self._emit_toast("error", "Setup is running — wait for it to finish first.")
                return False
            busy = rt.proc is not None or rt.status in ("starting", "running", "stopping") or rt.worker is not None
            if not busy:
                return self.start(pid)
            rt.restart_after_stop = True
        self._stop_internal(pid, force=False)
        return True

    def _phase(self, rt: _Runtime) -> str:
        """'stop' to stop, 'restart' to relaunch, 'run' to continue."""
        if self._closing or rt.kill_requested:
            rt.restart_after_stop = False
            return "stop"
        if rt.stop_requested or rt.stop_event.is_set():
            if rt.restart_after_stop:
                rt.restart_after_stop = False
                rt.stop_requested = False
                rt.kill_requested = False
                rt.stop_event.clear()
                return "restart"
            return "stop"
        return "run"

    def _write_stdin(self, proc, line: str) -> None:
        try:
            if proc.stdin and not proc.stdin.closed:
                with self._stdin_lock:
                    proc.stdin.write((line + "\n").encode("utf-8"))
                    proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def _wait_exit(self, proc, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            time.sleep(0.15)
        return proc.poll() is not None

    def _graceful_stop(self, pid: str, proc) -> None:
        if proc.poll() is not None:
            return
        self._publish_log(pid, "sys", "[bench] Stopping server — saving world and exiting…")
        self._write_stdin(proc, "save")
        if self._wait_exit(proc, STOP_SAVE_WAIT):
            return
        self._write_stdin(proc, "exit")
        if self._wait_exit(proc, STOP_EXIT_WAIT):
            return
        self._publish_log(pid, "sys", "[bench] Server did not exit in time — ending the process.")
        self._force_kill_proc(pid, proc)

    def _force_kill_proc(self, pid: str, proc) -> None:
        if proc.poll() is None:
            self._publish_log(pid, "sys", f"[bench] Ending server process (pid {proc.pid})…")
            steamcmd_tool.taskkill(proc.pid, tree=True, wait=True)

    def send_command(self, pid: str, line: str) -> bool:
        line = (line or "").strip()
        if not line:
            return False
        with self._lock:
            rt = self._runtimes.get(pid)
            proc = rt.proc if rt else None
        if proc is None or proc.poll() is not None:
            self._emit_toast("error", "Server is not running.")
            return False
        self._publish_log(pid, "cmd", f"> {line}")
        self._write_stdin(proc, line)
        return True

    # ------------------------------------------------------------ supervisor
    def _rotate_server_log(self, logs: Path) -> None:
        p = logs / "server.log"
        try:
            if p.exists() and p.stat().st_size > 0:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                dest = logs / f"server-{stamp}.log"
                n = 2
                while dest.exists():
                    dest = logs / f"server-{stamp}-{n}.log"
                    n += 1
                os.replace(str(p), str(dest))
            olds = sorted(logs.glob("server-*.log"), key=lambda q: q.name)
            for old in olds[:-LOG_ROTATE_KEEP] if len(olds) > LOG_ROTATE_KEEP else []:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _run_instance(self, pid: str) -> None:
        rt = self._runtimes.get(pid)
        if rt is None:
            return
        final_status = "stopped"
        exit_code = None
        problem = ""
        onlinefix_retries = 0
        try:
            while True:
                phase = self._phase(rt)
                if phase == "stop":
                    break
                profile = store.get(pid)
                if not profile:
                    problem = "Profile was deleted."
                    break
                sdir = Path(profile["serverDir"] or store.DEFAULT_SERVER_DIR)
                exe = sdir / SERVER_EXE
                if not exe.is_file():
                    problem = "valheim_server.exe was not found in the server folder. Pick the Online-Fix .zip on the Dashboard first."
                    break
                try:
                    if fixer.repair_layout(sdir, log=lambda m: self._publish_log(pid, "sys", m)):
                        self._publish_log(pid, "sys", "[bench] Repaired the Online-Fix server layout (valheim_Data\\Managed).")
                except fixer.FixError as exc:
                    problem = str(exc)
                    break
                if self.require_steam:
                    ok = steamcmd_tool.wait_for_steam(
                        timeout=STEAM_WAIT,
                        log=lambda m: self._publish_log(pid, "sys", m),
                        should_cancel=rt.stop_event.is_set,
                    )
                    if not ok:
                        phase = self._phase(rt)
                        if phase == "stop":
                            break
                        if phase == "restart":
                            continue
                        problem = "Steam is not running. Open regular Steam, then start the server again."
                        break
                    phase = self._phase(rt)
                    if phase == "stop":
                        break
                    if phase == "restart":
                        continue
                try:
                    savedir_path = Path(store.resolve_savedir(profile))
                    worlds = savedir_path / "worlds_local"
                    if worlds.is_dir() and any(worlds.iterdir()):
                        meta = store.create_backup(profile, "pre-start")
                        try:
                            store.prune_backups(profile, BACKUPS_KEEP)
                        except Exception:
                            pass
                        self._publish_log(pid, "sys", f"[bench] World backed up before start ({meta['name']}).")
                except Exception as exc:
                    savedir_path = Path(store.resolve_savedir(profile))
                    self._publish_log(pid, "sys", f"[bench] Pre-start backup skipped: {exc}")
                phase = self._phase(rt)
                if phase == "stop":
                    break
                if phase == "restart":
                    continue
                logs = store.logs_dir(pid)
                logs.mkdir(parents=True, exist_ok=True)
                log_path = logs / "server.log"
                self._rotate_server_log(logs)
                savedir_path.mkdir(parents=True, exist_ok=True)
                args = build_server_command(profile, savedir_path, log_path)
                env = _build_env(profile)
                try:
                    proc = subprocess.Popen(
                        [str(exe)] + args, cwd=str(sdir), env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        creationflags=NO_WINDOW,
                    )
                except OSError as exc:
                    problem = f"Could not launch valheim_server.exe: {exc}"
                    break
                now = time.time()
                with self._lock:
                    rt.proc = proc
                    rt.started_at = now
                    rt.exit_code = None
                    rt.recent = {}
                    rt.status = "starting"
                self._emit_state(pid)
                self._publish_log(pid, "sys", f"[bench] Launched valheim_server.exe (pid {proc.pid}).")
                self._publish_log(pid, "sys", "[bench] " + mask_command([SERVER_EXE] + args))
                tail_stop = threading.Event()
                out_t = threading.Thread(target=self._pipe_reader, args=(rt, proc.stdout, "out"), daemon=True)
                err_t = threading.Thread(target=self._pipe_reader, args=(rt, proc.stderr, "err"), daemon=True)
                tail_t = threading.Thread(target=self._tail_worker, args=(rt, log_path, tail_stop), daemon=True)
                out_t.start()
                err_t.start()
                tail_t.start()
                if rt.kill_requested or self._closing:
                    rt.restart_after_stop = False
                    self._force_kill_proc(pid, proc)
                elif rt.stop_requested:
                    with self._lock:
                        rt.status = "stopping"
                    self._emit_state(pid)
                    threading.Thread(target=self._graceful_stop, args=(pid, proc), daemon=True).start()
                became_running = False
                onlinefix_msg = ""
                next_dialog_check = now + ONLINEFIX_DIALOG_POLL
                dialog_deadline = now + ONLINEFIX_DIALOG_WINDOW
                while proc.poll() is None:
                    if not onlinefix_msg and time.time() < dialog_deadline and time.time() >= next_dialog_check:
                        next_dialog_check = time.time() + ONLINEFIX_DIALOG_POLL
                        msg = _onlinefix_dialog_error(proc.pid)
                        if msg:
                            onlinefix_msg = msg
                            self._publish_log(pid, "sys", f"[bench] Online-Fix reported: {msg}")
                            self._publish_log(pid, "sys", "[bench] Closing the server and retrying with a repaired layout…")
                            self._force_kill_proc(pid, proc)
                            if proc.poll() is None:
                                try:
                                    proc.kill()
                                except OSError:
                                    pass
                    if not onlinefix_msg and not became_running and time.time() - now >= RUNNING_DELAY:
                        became_running = True
                        onlinefix_retries = 0
                        if rt.proc is proc and rt.status == "starting":
                            with self._lock:
                                rt.status = "running"
                            self._emit_state(pid)
                            self._publish_log(pid, "sys", "[bench] Server is running.")
                            prof = store.get(pid)
                            if prof and prof.get("tunnelAuto") and playit.load_secret():
                                self.start_tunnel(pid, auto=True)
                    time.sleep(0.15)
                exit_code = proc.returncode
                self.stop_tunnel(pid)
                tail_stop.set()
                tail_t.join(2.0)
                out_t.join(1.5)
                err_t.join(1.5)
                for pipe in (proc.stdout, proc.stderr, proc.stdin):
                    try:
                        if pipe:
                            pipe.close()
                    except OSError:
                        pass
                with self._lock:
                    rt.proc = None
                if onlinefix_msg and not (rt.kill_requested or rt.stop_requested or self._closing):
                    if onlinefix_retries < ONLINEFIX_RETRIES:
                        onlinefix_retries += 1
                        self._publish_log(
                            pid, "sys",
                            f"[bench] Retrying server launch ({onlinefix_retries} of {ONLINEFIX_RETRIES})…",
                        )
                        time.sleep(ONLINEFIX_RETRY_DELAY)
                        continue
                    problem = (
                        f"Online-Fix could not load its managed files ({onlinefix_msg}). "
                        "Apply the Online-Fix .zip again if this keeps happening."
                    )
                    final_status = "crashed"
                    break
                if rt.restart_after_stop and not rt.kill_requested and not self._closing:
                    rt.restart_after_stop = False
                    rt.stop_requested = False
                    rt.kill_requested = False
                    rt.stop_event.clear()
                    self._publish_log(pid, "sys", "[bench] Restarting server…")
                    continue
                if rt.kill_requested or rt.stop_requested or self._closing:
                    final_status = "stopped"
                    break
                prof = store.get(pid) or profile
                now = time.time()
                rt.restart_times = [t for t in rt.restart_times if now - t < RESTART_WINDOW]
                self._publish_log(pid, "err", f"[bench] Server exited unexpectedly (exit code {exit_code}).")
                if prof.get("autoRestart", True) and len(rt.restart_times) < RESTART_MAX:
                    rt.restart_times.append(now)
                    delay = max(1, int(prof.get("restartDelaySec") or 10))
                    n = len(rt.restart_times)
                    self._publish_log(pid, "sys", f"[bench] Auto-restart in {delay}s (restart {n} of {RESTART_MAX} within 10 minutes)…")
                    self._emit_toast("warn", f"Server exited unexpectedly — restarting in {delay}s.")
                    with self._lock:
                        rt.status = "crashed"
                        rt.exit_code = exit_code
                    self._emit_state(pid)
                    if rt.stop_event.wait(delay):
                        phase = self._phase(rt)
                        if phase == "restart":
                            continue
                        final_status = "stopped"
                        break
                    if self._closing or rt.kill_requested:
                        final_status = "stopped"
                        break
                    continue
                if prof.get("autoRestart", True):
                    problem = f"Server keeps crashing — auto-restart paused after {RESTART_MAX} restarts within 10 minutes."
                final_status = "crashed"
                break
        except Exception as exc:
            problem = f"Server supervisor error: {exc}"
        finally:
            try:
                self.stop_tunnel(pid)
            except Exception:
                pass
            with self._lock:
                rt.proc = None
                rt.status = final_status
                rt.exit_code = exit_code
                rt.kill_requested = False
                rt.stop_requested = False
                rt.stop_event.clear()
                rt.restart_after_stop = False
                if rt.worker is threading.current_thread():
                    rt.worker = None
            self._emit_state(pid)
            if problem:
                self._publish_log(pid, "err", "[bench] " + problem)
                self._emit_toast("error", problem)
            elif final_status == "crashed":
                self._emit_toast("error", "Server crashed — check the Console tab.")

    # ------------------------------------------------------------ setup: install + fix
    def setup_from_zip(self, pid: str, zip_path: str) -> bool:
        zip_path = (zip_path or "").strip()
        profile = store.get(pid)
        if not profile:
            self._emit_toast("error", "That server profile no longer exists.")
            return False
        with self._lock:
            rt = self._rt(pid)
            if rt.task is not None:
                self._emit_toast("error", "A setup task is already running. Cancel it or wait for it to finish.")
                return False
            if rt.status in ("starting", "running", "stopping") or rt.proc is not None:
                self._emit_toast("error", "Stop the server before applying the Online-Fix .zip.")
                return False
            if not zip_path or not Path(zip_path).is_file():
                self._emit_toast("error", "That archive was not found. Pick the Online-Fix .zip file again.")
                return False
            try:
                precheck = fixer.precheck_zip(zip_path)
            except Exception as exc:
                precheck = f"Could not read that archive: {exc}"
            if precheck:
                self._publish_log(pid, "err", "[bench] " + precheck)
                self._emit_toast("error", precheck)
                return False
            cancel = threading.Event()
            rt.install_cancel = cancel
            rt.task = {"kind": "setup", "label": "Preparing…", "detail": Path(zip_path).name}
            rt.status = "installing"
            th = threading.Thread(target=self._setup_worker, args=(pid, zip_path, cancel), name=f"setup-{pid}", daemon=True)
            rt.task_thread = th
            self._emit_state(pid)
        th.start()
        return True

    def cancel_task(self, pid: str) -> None:
        with self._lock:
            rt = self._runtimes.get(pid)
            cancel = rt.install_cancel if rt else None
            if cancel is None:
                return
        if not cancel.is_set():
            self._publish_log(pid, "sys", "[bench] Cancelling setup…")
            cancel.set()

    def _run_steamcmd_install(self, pid: str, sdir: Path, rt: _Runtime, cancel: threading.Event) -> None:
        log = lambda m: self._setup_log(pid, m)
        profile = store.get(pid) or {}
        self._set_task(pid, "Getting SteamCMD…")
        exe = steamcmd_tool.find_steamcmd(profile) or steamcmd_tool.ensure_steamcmd(
            log=log, should_cancel=cancel.is_set, profile=profile)
        if cancel.is_set():
            raise _SetupCancelled()
        self._set_task(pid, "Preparing SteamCMD…")
        rc = steamcmd_tool.bootstrap_steamcmd(exe, log=log, should_cancel=cancel.is_set)
        if cancel.is_set():
            raise _SetupCancelled()
        if rc != 0:
            raise steamcmd_tool.SteamCmdError(
                f"SteamCMD could not prepare itself (code {rc}). Check the Console tab and try again.")
        beta = (profile.get("steamBeta") or steamcmd_tool.DEFAULT_BETA).strip()
        args = steamcmd_tool.run_install(exe, str(sdir), beta)

        def _hook(proc) -> None:
            with self._lock:
                rt.steam_proc = proc

        attempts = 2
        last_error = ""
        for attempt in range(1, attempts + 1):
            suffix = f" (attempt {attempt})" if attempt > 1 else ""
            self._set_task(pid, f"Installing Valheim dedicated server (app {steamcmd_tool.SERVER_APP_ID}, beta {beta})…{suffix}")
            log("[bench] " + subprocess.list2cmdline(args))
            rc, last_error = steamcmd_tool.run_streamed(
                args, Path(exe).parent, log=log, should_cancel=cancel.is_set, on_proc=_hook)
            if cancel.is_set():
                raise _SetupCancelled()
            log(f"[steamcmd] SteamCMD finished (exit code {rc}).")
            if (sdir / SERVER_EXE).is_file():
                log("[steamcmd] Valheim dedicated server is installed.")
                return
            if attempt < attempts:
                log("[steamcmd] The server is not on disk yet — SteamCMD updated itself; retrying the install…")
                time.sleep(1.0)
        detail = f" ({last_error[:200]})" if last_error else ""
        raise steamcmd_tool.SteamCmdError(
            f"SteamCMD finished (code {rc}) but valheim_server.exe was not installed{detail}. "
            "Check the Console tab and try again."
        )

    def _setup_worker(self, pid: str, zip_path: str, cancel: threading.Event) -> None:
        report = None
        error = None
        cancelled = False
        try:
            profile = store.get(pid)
            if not profile:
                raise _SetupCancelled()
            sdir = Path(profile.get("serverDir") or store.DEFAULT_SERVER_DIR)
            sdir.mkdir(parents=True, exist_ok=True)
            log = lambda m: self._setup_log(pid, m)
            exe = sdir / SERVER_EXE
            data_ok = any((sdir / n).is_dir() for n in ("valheim_server_Data", "valheim_Data", "valheim_dedicated_data"))
            if exe.is_file() and data_ok:
                log("[bench] Dedicated server files already installed — skipping SteamCMD.")
            else:
                rt = self._runtimes[pid]
                self._run_steamcmd_install(pid, sdir, rt, cancel)
            if cancel.is_set():
                raise _SetupCancelled()
            self._set_task(pid, "Applying Online-Fix files…")
            log(f"[bench] Applying Online-Fix archive: {Path(zip_path).name}")
            report = fixer.apply_fix_zip(sdir, zip_path, log=log, should_cancel=cancel.is_set)
            store.update(pid, {
                "fixZip": str(zip_path),
                "fixAppliedAt": int(time.time() * 1000),
                "fixReport": report["report"],
                "serverDir": str(sdir),
            })
            log("[bench] Setup complete. " + report["summary"])
        except _SetupCancelled:
            cancelled = True
        except fixer.FixCancelled:
            cancelled = True
        except (fixer.FixError, steamcmd_tool.SteamCmdError) as exc:
            if cancel.is_set():
                cancelled = True
            else:
                error = str(exc)
        except Exception as exc:
            error = f"Unexpected setup error: {exc}"
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is not None:
                rt.task = None
                rt.install_cancel = None
                if rt.task_thread is threading.current_thread():
                    rt.task_thread = None
                if rt.status == "installing":
                    rt.status = "stopped"
        self._emit_state(pid)
        if cancelled:
            self._publish_log(pid, "sys", "[bench] Setup cancelled.")
            self._emit_toast("info", "Setup cancelled.")
        elif error:
            self._publish_log(pid, "err", "[bench] Setup failed: " + error)
            self._emit_toast("error", "Setup failed: " + error[:280])
        elif report is not None:
            self._emit({"type": "report", "profileId": pid, "report": report})
            self._emit({"type": "profiles"})
            self._emit_toast("ok", "Online-Fix ready — press Start to launch your server.")

    # ------------------------------------------------------------ playit.gg
    def playit_state(self, pid: str) -> dict:
        with self._lock:
            rt = self._runtimes.get(pid)
            profile = store.get(pid) or {}
            tunnel = dict(rt.tunnel) if rt else {"status": "off", "address": "", "error": ""}
            server_active = bool(rt and (rt.status in ("starting", "running") or (rt.proc is not None and rt.tunnel["status"] in ("starting", "online"))))
            status = rt.status if rt else "stopped"
        with self._link_lock:
            linking = self._link["cancel"] is not None
            claim_url = self._link["url"] if linking else None
        address = tunnel.get("address") or profile.get("tunnelAddress") or ""
        return {
            "linked": bool(playit.load_secret()),
            "linking": linking,
            "claim_url": claim_url,
            "status": tunnel.get("status") or "off",
            "address": address,
            "error": tunnel.get("error") or "",
            "auto": bool(profile.get("tunnelAuto", True)),
            "serverActive": server_active,
            "serverStatus": status,
        }

    def _emit_tunnel(self, pid: str | None = None) -> None:
        if pid is not None:
            ids = [pid]
        else:
            ids = list({p["id"] for p in store.list_profiles()} | set(self._runtimes.keys()))
        for p in ids:
            ev = {"type": "tunnel", "profileId": p}
            ev.update(self.playit_state(p))
            self._emit(ev)

    @staticmethod
    def _playit_error_text(exc: "playit.PlayitError") -> str:
        code = getattr(exc, "code", "") or ""
        msg = str(exc) or code
        mapping = {
            "AgentOverLimit": "this agent is over playit.gg's tunnel limit — remove an old tunnel on playit.gg or upgrade your plan.",
            "AgentDisabledOverLimit": "this agent is over playit.gg's tunnel limit — remove an old tunnel on playit.gg or upgrade your plan.",
            "AgentVersionTooOld": "the playit.gg agent is too old for this tunnel type.",
            "NotLinked": "playit.gg is not linked yet.",
            "Timeout": "playit.gg did not finish within the time limit. Try again.",
            "TooManyRequests": "playit.gg is rate limiting requests — wait a few seconds and try again.",
            "NetworkError": "could not reach playit.gg — check your internet connection.",
            "AgentExited": "the playit.gg agent stopped right after starting." + (f" ({msg})" if msg and msg != code else ""),
            "ChecksumMismatch": "the playit.gg agent download failed verification. Try again.",
            "DownloadFailed": msg if msg != code else "could not download the playit.gg agent.",
            "NoAddress": "playit.gg did not return a public address.",
            "UnsupportedPlatform": "playit.gg is only available on Windows.",
            "UserRejected": "the link was rejected on playit.gg.",
            "InvalidAgentKey": "the playit.gg link is no longer valid — link playit.gg again.",
        }
        if code in mapping:
            return mapping[code]
        return msg

    def link_playit(self) -> bool:
        if playit.load_secret():
            self._emit_toast("info", "playit.gg is already linked.")
            return False
        with self._link_lock:
            if self._link["cancel"] is not None:
                return False
            code = playit.generate_claim_code()
            url = playit.claim_url(code)
            cancel = threading.Event()
            self._link = {"cancel": cancel, "code": code, "url": url}
        self._emit_tunnel()
        th = threading.Thread(target=self._link_worker, args=(code, url, cancel), name="playit-link", daemon=True)
        th.start()
        return True

    def cancel_link(self) -> None:
        with self._link_lock:
            cancel = self._link["cancel"]
        if cancel is not None:
            cancel.set()

    def _link_worker(self, code: str, url: str, cancel: threading.Event) -> None:
        opened = False
        try:
            # playit.gg's claim page shows "Agent is offline" until the agent
            # registers the code. Register first, then open the browser, so the
            # page lands on the approve screen immediately.
            playit.register_claim(code)
            if cancel.is_set():
                raise playit.PlayitError("Cancelled")
            self._broadcast_log("playit", f"[playit] Approve the link in your browser: {url}")
            try:
                self._open_url(url)
            except Exception:
                pass
            secret = playit.wait_for_claim(code, should_cancel=cancel.is_set, timeout=900, interval=1.0)
            if cancel.is_set():
                raise playit.PlayitError("Cancelled")
            playit.save_secret(secret)
            with self._link_lock:
                self._link = {"cancel": None, "code": None, "url": None}
            self._broadcast_log("playit", "[playit] Linked! This PC is now connected to playit.gg.")
            self._emit_toast("ok", "playit.gg linked — start the server to get your public address.")
            opened = True
        except playit.PlayitError as exc:
            with self._link_lock:
                self._link = {"cancel": None, "code": None, "url": None}
            if exc.code == "Cancelled" or cancel.is_set():
                self._broadcast_log("playit", "[playit] Link cancelled.")
                self._emit_toast("info", "playit.gg link cancelled.")
            else:
                msg = self._playit_error_text(exc)
                self._broadcast_log("playit", f"[playit] Link failed: {msg}")
                self._emit_toast("error", "playit.gg link failed: " + msg)
        except Exception as exc:
            with self._link_lock:
                self._link = {"cancel": None, "code": None, "url": None}
            self._broadcast_log("playit", f"[playit] Link failed: {exc}")
            self._emit_toast("error", f"playit.gg link failed: {exc}")
        finally:
            self._emit_tunnel()
            if opened:
                for pid, rt in list(self._runtimes.items()):
                    prof = store.get(pid)
                    if (prof and prof.get("tunnelAuto") and rt.proc is not None
                            and rt.status in ("starting", "running") and rt.tunnel["status"] == "off"):
                        self.start_tunnel(pid, auto=True)

    def unlink_playit(self) -> None:
        self.cancel_link()
        with self._lock:
            for rt in self._runtimes.values():
                rt.tunnel_gen += 1
                rt.tunnel = {"status": "off", "address": "", "error": ""}
        playit.delete_secret()
        self._broadcast_log("playit", "[playit] Unlinked from playit.gg.")
        self._emit_toast("info", "playit.gg unlinked.")
        self._emit_tunnel()
        self._maybe_stop_agent()

    def start_tunnel(self, pid: str, auto: bool = False) -> bool:
        with self._lock:
            rt = self._runtimes.get(pid)
            profile = store.get(pid)
            if rt is None or not profile:
                return False
            active = rt.proc is not None and rt.status in ("starting", "running")
            if not active:
                if not auto:
                    self._emit_toast("error", "Start the server first, then turn on the public address.")
                return False
            if rt.tunnel["status"] in ("starting", "online"):
                return True
            secret = playit.load_secret()
            if not secret:
                if not auto:
                    self._emit_toast("error", "Link playit.gg first — it's free and takes one click.")
                self._emit_tunnel(pid)
                return False
            rt.tunnel_gen += 1
            gen = rt.tunnel_gen
            rt.tunnel = {"status": "starting", "address": profile.get("tunnelAddress") or "", "error": ""}
            port = profile["port"]
        self._emit_tunnel(pid)
        self._publish_log(pid, "playit", f"[playit] Creating a public UDP tunnel for port {port}…")
        th = threading.Thread(target=self._tunnel_worker, args=(pid, port, gen), name=f"playit-{pid}", daemon=True)
        th.start()
        return True

    def stop_tunnel(self, pid: str, reason: str = "") -> None:
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                return
            was_active = rt.tunnel["status"] in ("starting", "online")
            rt.tunnel_gen += 1
            rt.tunnel = {"status": "off", "address": rt.tunnel.get("address") or "", "error": ""}
        if was_active:
            self._publish_log(pid, "playit", "[playit] Public tunnel stopped.")
        self._emit_tunnel(pid)
        self._maybe_stop_agent()

    def _tunnel_cancelled(self, pid: str, gen: int) -> bool:
        rt = self._runtimes.get(pid)
        return self._closing or rt is None or rt.tunnel_gen != gen or rt.proc is None

    def _tunnel_worker(self, pid: str, port: int, gen: int) -> None:
        rt = self._runtimes.get(pid)
        if rt is None:
            return
        cancelled = lambda: self._tunnel_cancelled(pid, gen)
        log = lambda m: self._publish_log(pid, "playit", m)

        def fail(msg: str) -> None:
            with self._lock:
                if rt.tunnel_gen != gen:
                    return
                rt.tunnel = {"status": "error", "address": rt.tunnel.get("address") or "", "error": msg}
            log("[playit] " + msg)
            self._emit_toast("error", "playit.gg: " + msg)
            self._emit_tunnel(pid)
            self._maybe_stop_agent()

        try:
            secret = playit.load_secret()
            if not secret:
                raise playit.PlayitError("NotLinked")
            self._ensure_agent(log, cancelled)
            if cancelled():
                return
            tunnel = playit.ensure_tunnel(
                secret, port, tunnel_type=playit.TUNNEL_TYPE, name=playit.tunnel_name(port),
                should_cancel=cancelled, timeout=90,
            )
            if cancelled():
                return
            address = str(tunnel.get("display_address") or "").strip()
            if not address:
                raise playit.PlayitError("NoAddress")
            with self._lock:
                if rt.tunnel_gen != gen:
                    return
                rt.tunnel = {"status": "online", "address": address, "error": ""}
            store.update(pid, {"tunnelAddress": address})
            log(f"[playit] Public address is live: {address}")
            self._emit_toast("ok", f"Public address ready: {address}")
            self._emit({"type": "profiles"})
            self._emit_tunnel(pid)
        except playit.PlayitError as exc:
            if exc.code == "Cancelled" or cancelled():
                return
            if exc.code == "InvalidAgentKey":
                self._drop_invalid_link(pid)
                return
            fail(self._playit_error_text(exc))
        except Exception as exc:
            if cancelled():
                return
            fail(f"tunnel error: {exc}")

    def _drop_invalid_link(self, pid: str) -> None:
        """playit.gg rejected the stored key — clear it so the user can link again."""
        playit.delete_secret()
        with self._lock:
            for rt in self._runtimes.values():
                if rt.tunnel["status"] in ("starting", "online"):
                    rt.tunnel = {"status": "off", "address": rt.tunnel.get("address") or "", "error": ""}
        msg = self._playit_error_text(playit.PlayitError("InvalidAgentKey"))
        self._publish_log(pid, "playit", "[playit] " + msg)
        self._emit_toast("error", "playit.gg: " + msg)
        self._emit_tunnel()
        self._maybe_stop_agent()

    def _agent_log_tail(self, lines: int = 2) -> str:
        try:
            raw = playit.agent_log_path().read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        tail = [ln.strip() for ln in raw[-lines:] if ln.strip()]
        return " | ".join(tail)[-240:]

    def _kill_agent_locked(self) -> None:
        proc = self._agent_proc
        self._agent_proc = None
        if proc is not None and proc.poll() is None:
            steamcmd_tool.taskkill(proc.pid, tree=True, wait=True)

    def _ensure_agent(self, log, cancelled) -> None:
        with self._agent_lock:
            proc = self._agent_proc
            if proc is not None and proc.poll() is None:
                return
            self._agent_proc = None
            path = playit.get_agent_path(log=log, should_cancel=cancelled)
            if cancelled():
                raise playit.PlayitError("Cancelled")
            started = time.time() - 1.5
            try:
                proc = playit.spawn_agent(path)
            except OSError as exc:
                raise playit.PlayitError("AgentExited", f"could not start the agent: {exc}") from exc
            self._agent_proc = proc
            self._agent_started_at = started
            deadline = time.time() + AGENT_STARTUP_CHECK
            while time.time() < deadline:
                if cancelled():
                    self._kill_agent_locked()
                    raise playit.PlayitError("Cancelled")
                if proc.poll() is not None:
                    code = playit.agent_fatal_error(started)
                    self._agent_proc = None
                    detail = self._agent_log_tail(1)
                    msg = f"the agent exited right after starting (code {proc.returncode})"
                    if detail:
                        msg += f": {detail}"
                    raise playit.PlayitError(code or "AgentExited", msg)
                time.sleep(0.15)
            log(f"[playit] Agent running (pid {proc.pid}).")
            threading.Thread(target=self._agent_monitor, args=(proc, started), daemon=True).start()

    def _agent_monitor(self, proc, started: float) -> None:
        while True:
            if self._closing or self._agent_proc is not proc:
                return
            rc = proc.poll()
            if rc is not None:
                code = playit.agent_fatal_error(started - 2.0)
                with self._agent_lock:
                    if self._agent_proc is not proc:
                        return
                    self._agent_proc = None
                if code:
                    self._fail_tunnels(f"agent stopped: {self._playit_error_text(playit.PlayitError(code))}")
                else:
                    detail = self._agent_log_tail(1)
                    self._fail_tunnels("the playit.gg agent stopped unexpectedly" + (f" ({detail})" if detail else "") + ".")
                return
            code = playit.agent_fatal_error(started)
            if code:
                self._fail_tunnels(self._playit_error_text(playit.PlayitError(code)))
                with self._agent_lock:
                    if self._agent_proc is proc:
                        self._kill_agent_locked()
                return
            time.sleep(3.0)

    def _fail_tunnels(self, message: str) -> None:
        affected = False
        with self._lock:
            for pid, rt in self._runtimes.items():
                if rt.tunnel["status"] in ("starting", "online"):
                    rt.tunnel_gen += 1
                    rt.tunnel = {"status": "error", "address": rt.tunnel.get("address") or "", "error": message}
                    affected = True
                    self._emit_tunnel(pid)
        if affected:
            self._broadcast_log("playit", "[playit] " + message)
            self._emit_toast("error", "playit.gg: " + message)

    def _maybe_stop_agent(self) -> None:
        with self._lock:
            for rt in self._runtimes.values():
                if rt.tunnel["status"] in ("starting", "online"):
                    return
        with self._agent_lock:
            if self._agent_proc is None:
                return
            proc = self._agent_proc
            self._agent_proc = None
            if proc.poll() is None:
                steamcmd_tool.taskkill(proc.pid, tree=True, wait=False)

    # ------------------------------------------------------------ teardown
    def forget(self, pid: str) -> None:
        """Force-stops anything running for pid and drops its runtime state."""
        with self._lock:
            rt = self._runtimes.get(pid)
            if rt is None:
                return
            rt.stop_requested = True
            rt.kill_requested = True
            rt.restart_after_stop = False
            rt.stop_event.set()
            rt.tunnel_gen += 1
            if rt.install_cancel is not None:
                rt.install_cancel.set()
            proc, sp = rt.proc, rt.steam_proc
            worker, task_thread = rt.worker, rt.task_thread
        if proc is not None and proc.poll() is None:
            steamcmd_tool.taskkill(proc.pid, tree=True, wait=True)
        if sp is not None and sp.poll() is None:
            steamcmd_tool.taskkill(sp.pid, tree=True, wait=True)
        cur = threading.current_thread()
        for th in (worker, task_thread):
            if th is not None and th is not cur and th.is_alive():
                th.join(timeout=5.0)
        with self._lock:
            self._runtimes.pop(pid, None)
        self._maybe_stop_agent()

    def shutdown(self) -> None:
        self._closing = True
        self.cancel_link()
        with self._lock:
            runtimes = list(self._runtimes.values())
        for rt in runtimes:
            rt.stop_requested = True
            rt.kill_requested = True
            rt.restart_after_stop = False
            rt.stop_event.set()
            rt.tunnel_gen += 1
            if rt.install_cancel is not None:
                rt.install_cancel.set()
        for rt in runtimes:
            for proc in (rt.proc, rt.steam_proc):
                try:
                    if proc is not None and proc.poll() is None:
                        steamcmd_tool.taskkill(proc.pid, tree=True, wait=True)
                except Exception:
                    pass
        with self._agent_lock:
            proc = self._agent_proc
            self._agent_proc = None
        if proc is not None and proc.poll() is None:
            try:
                steamcmd_tool.taskkill(proc.pid, tree=True, wait=True)
            except Exception:
                pass
        cur = threading.current_thread()
        for rt in runtimes:
            for th in (rt.worker, rt.task_thread):
                if th is not None and th is not cur and th.is_alive():
                    th.join(timeout=4.0)
