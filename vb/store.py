"""Config, profiles and backup helpers for ValheimBench (stdlib only)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

if getattr(sys, "frozen", False):
    # Packaged .exe (PyInstaller): keep data next to the exe, not in the temp unpack dir.
    APP_ROOT = Path(sys.executable).resolve().parent
else:
    APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = APP_ROOT / "data"
CONFIG_FILE = DATA_DIR / "config.json"
INSTANCES_DIR = DATA_DIR / "instances"
BACKUPS_DIR = DATA_DIR / "backups"
STEAMCMD_DIR = DATA_DIR / "steamcmd"
TMP_DIR = DATA_DIR / "tmp"
DEFAULT_SERVER_DIR = APP_ROOT / "server"

LIMITS = {
    "name": 60,
    "serverName": 64,
    "worldName": 32,
    "password": 64,
    "extraArgs": 600,
    "env": 4000,
    "steamcmdPath": 400,
    "fixZip": 400,
}

WORLD_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_lock = threading.RLock()
_db = {"version": 1, "profiles": [], "install_id": ""}


def _ensure_dirs() -> None:
    for d in (DATA_DIR, INSTANCES_DIR, BACKUPS_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _install_id() -> str:
    if not _db.get("install_id"):
        _db["install_id"] = str(uuid.uuid4())
        save()
    return _db["install_id"]


def load() -> None:
    global _db
    with _lock:
        _ensure_dirs()
        if not CONFIG_FILE.exists():
            _db = {"version": 1, "profiles": [], "install_id": str(uuid.uuid4())}
            save()
            return
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), list):
                raise ValueError("bad shape")
            _db = {
                "version": 1,
                "profiles": [normalize(p) for p in raw["profiles"]],
                "install_id": str(raw.get("install_id") or uuid.uuid4()),
            }
        except Exception:
            bad = CONFIG_FILE.with_name(CONFIG_FILE.name + f".broken-{int(time.time())}")
            try:
                shutil.move(str(CONFIG_FILE), str(bad))
            except OSError:
                pass
            _db = {"version": 1, "profiles": [], "install_id": str(uuid.uuid4())}
            save()


def save() -> None:
    with _lock:
        _ensure_dirs()
        tmp = CONFIG_FILE.with_name(CONFIG_FILE.name + ".tmp")
        tmp.write_text(json.dumps(_db, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(CONFIG_FILE))


def _s(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def _b(value, fallback=False):
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return fallback


def _int(value, lo, hi, fallback):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, n))


def _pick(patch, base, key, fallback):
    if isinstance(patch, dict) and key in patch:
        return patch[key]
    if isinstance(base, dict) and key in base:
        return base[key]
    return fallback


def _fields(patch, base) -> dict:
    p = lambda key, fb: _pick(patch, base, key, fb)
    name = _s(p("name", "New server"), LIMITS["name"]).strip() or "New server"
    world = _s(p("worldName", "Dedicated"), LIMITS["worldName"]).strip() or "Dedicated"
    server_dir = _s(p("serverDir", str(DEFAULT_SERVER_DIR)), 400).strip() or str(DEFAULT_SERVER_DIR)
    report = p("fixReport", [])
    if not isinstance(report, list):
        report = []
    report = [str(line)[:500] for line in report[:400]]
    return {
        "name": name,
        "serverName": _s(p("serverName", "Valheim Server"), LIMITS["serverName"]).strip() or "Valheim Server",
        "worldName": world,
        "password": _s(p("password", "valheim"), LIMITS["password"]) or "valheim",
        "port": _int(p("port", 2456), 1024, 65535, 2456),
        "isPublic": _b(p("isPublic", False)),
        "crossplay": _b(p("crossplay", False)),
        "autoRestart": _b(p("autoRestart", True), True),
        "restartDelaySec": _int(p("restartDelaySec", 10), 1, 600, 10),
        "extraArgs": _s(p("extraArgs", ""), LIMITS["extraArgs"]).strip(),
        "env": _s(p("env", ""), LIMITS["env"]),
        "serverDir": server_dir,
        "savedir": _s(p("savedir", ""), 400).strip(),
        "steamcmdPath": _s(p("steamcmdPath", ""), LIMITS["steamcmdPath"]).strip(),
        "steamBeta": _s(p("steamBeta", "default_old"), 32).strip(),
        "fixZip": _s(p("fixZip", ""), LIMITS["fixZip"]).strip(),
        "fixAppliedAt": _int(p("fixAppliedAt", 0), 0, 10**15, 0),
        "fixReport": report,
        "tunnelAuto": _b(p("tunnelAuto", True), True),
        "tunnelAddress": _s(p("tunnelAddress", ""), 300).strip(),
    }


def _new_id() -> str:
    return "p_" + uuid.uuid4().hex[:8]


def normalize(src) -> dict:
    src = src if isinstance(src, dict) else {}
    f = _fields(src, None)
    now = int(time.time() * 1000)
    pid = src.get("id") if isinstance(src.get("id"), str) and re.match(r"^[A-Za-z0-9_]+$", src["id"]) else _new_id()
    out = {"id": pid, **f}
    out["createdAt"] = _int(src.get("createdAt"), 0, 10**15, now)
    out["updatedAt"] = _int(src.get("updatedAt"), 0, 10**15, now)
    return out


def list_profiles() -> list[dict]:
    with _lock:
        return [dict(p) for p in _db["profiles"]]


def get(pid: str) -> dict | None:
    with _lock:
        for p in _db["profiles"]:
            if p["id"] == pid:
                return dict(p)
        return None


def create(name: str = "My Valheim Server") -> dict:
    with _lock:
        now = int(time.time() * 1000)
        p = normalize({"name": name, "createdAt": now, "updatedAt": now})
        _db["profiles"].append(p)
        save()
        return dict(p)


def update(pid: str, patch: dict) -> dict | None:
    with _lock:
        for i, existing in enumerate(_db["profiles"]):
            if existing["id"] == pid:
                merged = {**existing, **_fields(patch or {}, existing)}
                merged["id"] = existing["id"]
                merged["createdAt"] = existing["createdAt"]
                merged["updatedAt"] = int(time.time() * 1000)
                _db["profiles"][i] = merged
                save()
                return dict(merged)
        return None


def remove(pid: str) -> bool:
    with _lock:
        before = len(_db["profiles"])
        _db["profiles"] = [p for p in _db["profiles"] if p["id"] != pid]
        if len(_db["profiles"]) != before:
            save()
            return True
        return False


def validate_for_start(p: dict) -> list[str]:
    errors = []
    sdir = p.get("serverDir") or ""
    if not sdir:
        errors.append("Server folder is not set. Choose the Online-Fix zip on the Dashboard to set everything up.")
    elif not (Path(sdir) / "valheim_server.exe").is_file():
        errors.append("valheim_server.exe was not found in the server folder. Pick the Online-Fix .zip on the Dashboard — the server files install automatically first.")
    if not (p.get("serverName") or "").strip():
        errors.append("Server name is empty.")
    if not WORLD_RE.match(p.get("worldName") or ""):
        errors.append("World name must be 1-32 characters: letters, numbers, underscore or dash (no spaces).")
    pw = p.get("password") or ""
    if len(pw) < 5 or re.search(r"[\s\"']", pw):
        errors.append("Password must be at least 5 characters with no spaces or quotes.")
    port = p.get("port")
    if not isinstance(port, int) or port < 1024 or port > 65535:
        errors.append("Port must be between 1024 and 65535.")
    return errors


def resolve_savedir(p: dict) -> str:
    if p.get("savedir"):
        return str(Path(p["savedir"]).expanduser().resolve())
    return str((INSTANCES_DIR / p["id"] / "savedir").resolve())


def instance_dir(pid: str) -> Path:
    return INSTANCES_DIR / pid


def logs_dir(pid: str) -> Path:
    return INSTANCES_DIR / pid / "logs"


def backup_root(pid: str) -> Path:
    return BACKUPS_DIR / pid


# ---------------------------------------------------------------- backups

LIST_FILES = ("adminlist.txt", "bannedlist.txt", "permittedlist.txt")
SAFE_BACKUP_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _timestamp_name() -> str:
    return time.strftime("%Y-%m-%d_%H-%M-%S")


def _dir_stats(path: Path) -> tuple[int, int]:
    size = 0
    files = 0
    if not path.exists():
        return 0, 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            try:
                st = os.stat(os.path.join(root, n))
                size += st.st_size
                files += 1
            except OSError:
                pass
    return size, files


def create_backup(p: dict, reason: str = "manual") -> dict:
    savedir = Path(resolve_savedir(p))
    worlds = savedir / "worlds_local"
    if not worlds.is_dir():
        raise RuntimeError("No world files yet — start the server once so Valheim creates the world folder.")
    size, files = _dir_stats(worlds)
    if files == 0:
        raise RuntimeError("World folder is empty — nothing to back up yet.")
    root = backup_root(p["id"])
    root.mkdir(parents=True, exist_ok=True)
    name = _timestamp_name()
    n = 2
    while (root / name).exists():
        name = f"{_timestamp_name()}_{n}"
        n += 1
    dest = root / name
    dest.mkdir(parents=True)
    shutil.copytree(worlds, dest / "worlds_local")
    for fname in LIST_FILES:
        src = savedir / fname
        if src.is_file():
            try:
                shutil.copy2(src, dest / fname)
            except OSError:
                pass
    meta = {
        "name": name,
        "createdAt": int(time.time() * 1000),
        "reason": reason,
        "world": p.get("worldName", ""),
        "sizeBytes": size,
        "files": files,
    }
    (dest / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def list_backups(p: dict) -> list[dict]:
    root = backup_root(p["id"])
    out = []
    if not root.is_dir():
        return out
    for entry in root.iterdir():
        if not entry.is_dir() or not SAFE_BACKUP_RE.match(entry.name):
            continue
        meta = {}
        try:
            meta = json.loads((entry / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        size, files = _dir_stats(entry / "worlds_local")
        try:
            mtime = entry.stat().st_mtime * 1000
        except OSError:
            mtime = 0
        out.append({
            "name": entry.name,
            "createdAt": int(meta.get("createdAt") or mtime),
            "reason": meta.get("reason") or "backup",
            "world": meta.get("world") or "",
            "sizeBytes": size or int(meta.get("sizeBytes") or 0),
            "files": files or int(meta.get("files") or 0),
            "hasWorld": (entry / "worlds_local").is_dir(),
        })
    out.sort(key=lambda b: b["createdAt"], reverse=True)
    return out


def prune_backups(p: dict, keep: int = 8) -> int:
    """Keep newest `keep` backups total, never deleting the newest one."""
    backups = list_backups(p)
    removed = 0
    for b in backups[keep:]:
        try:
            shutil.rmtree(backup_root(p["id"]) / b["name"])
            removed += 1
        except OSError:
            pass
    return removed


def restore_backup(p: dict, name: str) -> dict:
    if not SAFE_BACKUP_RE.match(name or ""):
        raise RuntimeError("Invalid backup name.")
    src = backup_root(p["id"]) / name
    if not src.is_dir():
        raise RuntimeError("Backup not found.")
    worlds_src = src / "worlds_local"
    if not worlds_src.is_dir():
        raise RuntimeError("This backup has no worlds_local folder.")
    safety = None
    try:
        safety = create_backup(p, "pre-restore")["name"]
    except Exception:
        pass
    savedir = Path(resolve_savedir(p))
    savedir.mkdir(parents=True, exist_ok=True)
    worlds = savedir / "worlds_local"
    if worlds.exists():
        shutil.rmtree(worlds)
    shutil.copytree(worlds_src, worlds)
    for fname in LIST_FILES:
        s = src / fname
        if s.is_file():
            shutil.copy2(s, savedir / fname)
    return {"restored": name, "safetyBackup": safety}


def delete_backup(p: dict, name: str) -> bool:
    if not SAFE_BACKUP_RE.match(name or ""):
        raise RuntimeError("Invalid backup name.")
    d = backup_root(p["id"]) / name
    if not d.is_dir():
        return False
    shutil.rmtree(d)
    return True
