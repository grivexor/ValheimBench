"""SteamCMD bootstrap, server install command builder and Steam helpers."""

from __future__ import annotations

import codecs
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import store

SERVER_APP_ID = "896660"
DEFAULT_BETA = "default_old"
STEAMCMD_URL = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SteamCmdError(Exception):
    pass


def find_steamcmd(profile: dict | None = None) -> str | None:
    candidates: list[str] = []
    if profile and profile.get("steamcmdPath"):
        candidates.append(str(profile["steamcmdPath"]))
    candidates.append(str(store.STEAMCMD_DIR / "steamcmd.exe"))
    candidates.append(str(store.APP_ROOT / "steamcmd" / "steamcmd.exe"))
    candidates.append(r"C:\steamcmd\steamcmd.exe")
    for d in os.environ.get("PATH", "").split(os.pathsep):
        clean = d.strip().strip('"')
        if clean:
            candidates.append(os.path.join(clean, "steamcmd.exe"))
    for c in candidates:
        try:
            if c and os.path.isfile(c):
                return c
        except OSError:
            pass
    return None


def build_install_args(target_dir: str, beta: str = DEFAULT_BETA) -> list[str]:
    target = str(Path(target_dir).resolve())
    args = ["+force_install_dir", target, "+login", "anonymous", "+app_update", SERVER_APP_ID]
    beta = (beta or "").strip()
    if beta:
        args += ["-beta", beta]
    args += ["validate", "+quit"]
    return args


def ensure_steamcmd(log=None, should_cancel=None, profile: dict | None = None, attempts: int = 3) -> str:
    """Returns path to steamcmd.exe, downloading the official zip if needed.

    Transient network failures are retried (the CDN occasionally drops a
    connection mid-download).
    """
    log = log or (lambda _m: None)
    existing = find_steamcmd(profile)
    if existing:
        return existing
    dest = store.STEAMCMD_DIR
    dest.mkdir(parents=True, exist_ok=True)
    zip_path = dest / "steamcmd.zip"
    tmp_path = dest / "steamcmd.zip.part"
    last_exc: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        if should_cancel and should_cancel():
            raise SteamCmdError("SteamCMD download cancelled.")
        suffix = f" (attempt {attempt}/{attempts})" if attempt > 1 else ""
        log(f"[steamcmd] Downloading SteamCMD from {STEAMCMD_URL} …{suffix}")
        try:
            req = urllib.request.Request(STEAMCMD_URL, headers={"User-Agent": "ValheimBench/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_path, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                got = 0
                last_note = -1
                while True:
                    if should_cancel and should_cancel():
                        raise SteamCmdError("SteamCMD download cancelled.")
                    chunk = resp.read(128 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    if total:
                        pct = int(got * 100 / total)
                        if pct // 20 != last_note:
                            last_note = pct // 20
                            log(f"[steamcmd] Downloading… {pct}% ({got / 1048576:.1f}/{total / 1048576:.1f} MB)")
            if total and got != total:
                raise OSError(f"incomplete download ({got}/{total} bytes)")
            os.replace(tmp_path, zip_path)
            log(f"[steamcmd] Extracting {zip_path.name}…")
            with zipfile.ZipFile(zip_path) as zf:
                root = dest.resolve()
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    target = (dest / info.filename).resolve()
                    if not str(target).startswith(str(root) + os.sep):
                        raise SteamCmdError("SteamCMD zip contains an unsafe path.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
            last_exc = None
            break
        except SteamCmdError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < attempts:
                log(f"[steamcmd] Download failed ({exc}) — retrying…")
                time.sleep(2.0)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
    if last_exc is not None:
        raise SteamCmdError(f"Could not download/extract SteamCMD: {last_exc}") from last_exc
    exe = dest / "steamcmd.exe"
    if not exe.is_file():
        raise SteamCmdError("SteamCMD was downloaded but steamcmd.exe is missing after extraction.")
    log(f"[steamcmd] Ready: {exe}")
    return str(exe)


_PROGRESS_RE = re.compile(r"progress:\s*([0-9]+(?:\.[0-9]+)?)")
_DOWNLOAD_PCT_RE = re.compile(r"\[\s*([0-9]+)%\]")


def run_streamed(args: list[str], cwd, log=None, should_cancel=None, on_proc=None) -> tuple[int, str]:
    """Runs SteamCMD, streaming its output. Returns (exit_code, last_error_line).

    Exit code -1 means the run was cancelled. Progress lines are throttled so
    the console stays readable during the ~40 MB self-update.
    """
    log = log or (lambda _m: None)
    try:
        proc = subprocess.Popen(
            args, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
        )
    except OSError as exc:
        raise SteamCmdError(f"Could not start SteamCMD: {exc}") from exc
    if on_proc is not None:
        try:
            on_proc(proc)
        except Exception:
            pass
    q: queue.Queue = queue.Queue()

    def _pump() -> None:
        try:
            pipe = proc.stdout
            while True:
                chunk = pipe.read(4096) if pipe is not None else b""
                if not chunk:
                    break
                q.put(chunk)
        except (OSError, ValueError):
            pass
        finally:
            q.put(None)

    threading.Thread(target=_pump, daemon=True).start()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    last_pct = -10.0
    last_progress_at = 0.0
    last_error = ""
    cancelled = False
    done = False
    try:
        while True:
            if should_cancel and should_cancel():
                cancelled = True
                taskkill(proc.pid, tree=True, wait=True)
                break
            try:
                chunk = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None:
                done = True
                text = decoder.decode(b"", final=True) + buf
                buf = ""
            else:
                text = decoder.decode(chunk)
            buf += text
            parts = re.split(r"[\r\n]", buf)
            buf = parts.pop()
            for raw_line in parts:
                line = raw_line.strip()
                if not line:
                    continue
                upper = line.upper()
                if "ERROR" in upper or "FAILED" in upper:
                    last_error = line
                    log(f"[steamcmd] {line[:300]}")
                    continue
                m = _PROGRESS_RE.search(line)
                if m is None and "Downloading update" in line:
                    m = _DOWNLOAD_PCT_RE.search(line)
                if m is not None:
                    try:
                        pct = float(m.group(1))
                    except ValueError:
                        pct = 0.0
                    now = time.monotonic()
                    if pct >= last_pct + 2.0 or pct >= 100.0 or now - last_progress_at >= 10.0:
                        last_pct = pct
                        last_progress_at = now
                        log(f"[steamcmd] {line[:200]}")
                    continue
                log(f"[steamcmd] {line[:300]}")
            if done:
                if buf.strip():
                    log(f"[steamcmd] {buf.strip()[:300]}")
                break
    finally:
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass
        if on_proc is not None:
            try:
                on_proc(None)
            except Exception:
                pass
    if cancelled:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        return -1, last_error
    return proc.wait(), last_error


def bootstrap_steamcmd(exe: str, log=None, should_cancel=None, attempts: int = 3) -> int:
    """Runs `steamcmd.exe +quit` until the client is fully updated.

    The official steamcmd.zip ships only the bootstrapper. Its first run
    downloads the real client (~40 MB) and exits with code 7 after replacing
    its own files; the next run exits 0. Returns the last exit code (-1 when
    cancelled).
    """
    log = log or (lambda _m: None)
    cwd = Path(exe).resolve().parent
    rc = -1
    for attempt in range(1, max(1, attempts) + 1):
        if should_cancel and should_cancel():
            return -1
        log(f"[steamcmd] Preparing SteamCMD (step {attempt}/{attempts})…")
        rc, _err = run_streamed([exe, "+quit"], cwd, log=log, should_cancel=should_cancel)
        if rc == 0:
            log("[steamcmd] SteamCMD is ready.")
            return 0
        if should_cancel and should_cancel():
            return -1
        if attempt < attempts:
            log(f"[steamcmd] Self-update pass finished with code {rc}; starting the updated client again…")
            time.sleep(1.0)
    log(f"[steamcmd] SteamCMD is still not ready (code {rc}).")
    return rc



def run_install(exe: str, target_dir: str, beta: str = DEFAULT_BETA) -> list[str]:
    """Builds the argv for SteamCMD app_update (used by the manager)."""
    return [exe] + build_install_args(target_dir, beta)


def taskkill(pid: int | None, tree: bool = True, wait: bool = False) -> None:
    if not pid:
        return
    cmd = ["taskkill", "/PID", str(pid)]
    if tree:
        cmd.append("/T")
    cmd.append("/F")
    try:
        if wait:
            subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=20)
        else:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except Exception:
        pass


def is_steam_running() -> bool:
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq steam.exe", "/FO", "CSV", "/NH"],
            capture_output=True, timeout=15, creationflags=NO_WINDOW,
        )
        out = (res.stdout or b"").decode("utf-8", errors="ignore").lower()
        return "steam.exe" in out
    except Exception:
        return False


def open_steam() -> bool:
    try:
        os.startfile("steam://open/main")  # noqa: S606 - Windows shell launcher
        return True
    except Exception:
        pass
    try:
        subprocess.Popen(["cmd.exe", "/c", "start", "", "steam://open/main"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=NO_WINDOW)
        return True
    except Exception:
        return False


def wait_for_steam(timeout: float = 60.0, log=None, should_cancel=None, poll: float = 1.5) -> bool:
    """Waits for the regular Steam client. Tries to open it once if missing."""
    log = log or (lambda _m: None)
    if is_steam_running():
        return True
    log("[steam] Steam is not running — opening it (the Online-Fix server needs regular Steam running)…")
    open_steam()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if should_cancel and should_cancel():
            return False
        if is_steam_running():
            log("[steam] Steam is running.")
            return True
        time.sleep(poll)
    return is_steam_running()
