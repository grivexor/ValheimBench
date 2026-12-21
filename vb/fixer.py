"""Online-Fix archive handling: extract the player's fix .zip and lay it out
over the dedicated server automatically (stdlib only)."""

from __future__ import annotations

import os
import re
import shutil
import time
import zipfile
from pathlib import Path

from . import store

SERVER_EXE = "valheim_server.exe"
DEFAULT_DATA_DIR = "valheim_server_Data"
APP_ID = "892970"
MAX_FILES = 6000
MAX_TOTAL_BYTES = 2 * 1024 ** 3
MAX_ENTRY_BYTES = 1200 * 1024 ** 2

DATA_ALIASES = {
    "valheim_data",
    "valheim_server_data",
    "valheim_dedicated_data",
    "valheim_dedicated_server_data",
}
MIRROR_DATA_NAMES = ("valheim_Data", "valheim_dedicated_data")
SKIP_DIR_NAMES = {"__macosx", ".git", ".ds_store"}
ROOT_DIRS = {"bepinex", "doorstop_libs", "dotnet", "mono", "r2modman"}
JUNK_EXT = {".txt", ".md", ".nfo", ".url", ".lnk", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".doc", ".docx", ".rtf", ".html", ".htm", ".bat", ".cmd", ".vbs", ".ps1", ".exe"}


class FixError(Exception):
    pass


class FixCancelled(FixError):
    pass


def _noop(_msg: str) -> None:
    pass


def _check_cancel(should_cancel) -> None:
    if should_cancel and should_cancel():
        raise FixCancelled("Fix apply cancelled.")


# ------------------------------------------------------------------ extraction

def _safe_parts(info: zipfile.ZipInfo) -> list[str] | None:
    raw = info.filename.replace("\\", "/")
    if not raw or raw.endswith("/"):
        return None
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise FixError(f"Unsafe path in zip: {info.filename}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or any(p.lower() in SKIP_DIR_NAMES for p in parts):
        return None
    return parts


def _extract_zip(zip_path: Path, dest: Path, log, should_cancel, depth: int = 0) -> list[Path]:
    """Safely extracts zip_path under dest. Returns nested zips found."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        if depth == 0:
            raise FixError(f"That file is not a readable .zip archive: {exc}") from exc
        log(f"[fix] Skipped unreadable nested archive {zip_path.name}: {exc}")
        return []
    nested: list[Path] = []
    with zf:
        infos = zf.infolist()
        if len(infos) > 60000:
            raise FixError("The zip has too many entries to be an Online-Fix package.")
        declared = sum(max(0, i.file_size) for i in infos)
        if declared > MAX_TOTAL_BYTES * 2:
            raise FixError("The zip expands to an unreasonable size and was not extracted.")
        written = 0
        total = 0
        for info in infos:
            _check_cancel(should_cancel)
            if info.is_dir():
                continue
            parts = _safe_parts(info)
            if not parts:
                continue
            total += 1
            if total > MAX_FILES:
                raise FixError("The zip has too many files to be an Online-Fix package.")
            written += info.file_size
            if written > MAX_TOTAL_BYTES or info.file_size > MAX_ENTRY_BYTES:
                raise FixError("The zip expands past the size limit and was not extracted.")
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        _check_cancel(should_cancel)
                        chunk = src.read(512 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
            except FixCancelled:
                raise
            except (RuntimeError, zipfile.BadZipFile) as exc:
                raise FixError(f"Could not extract {info.filename}: {exc}") from exc
            if target.suffix.lower() == ".zip":
                nested.append(target)
    return nested


# ------------------------------------------------------------------ payload root

def _dir_score(d: Path, depth: int) -> tuple[int, int]:
    score = 0
    try:
        children = list(d.iterdir())
    except OSError:
        return (0, 0)
    names = {c.name.lower(): c for c in children}
    if any(n in names for n in DATA_ALIASES):
        score += 6
    if "steam_api64.dll" in names and names["steam_api64.dll"].is_file():
        score += 4
    elif any(n.startswith("steam_api") and n.endswith(".dll") and c.is_file() for n, c in names.items()):
        score += 3
    if "winhttp.dll" in names or "doorstop_config.ini" in names or "bepinex" in names:
        score += 3
    if "managed" in names and names["managed"].is_dir():
        score += 2
    if "plugins" in names and names["plugins"].is_dir():
        score += 2
    if "steam_appid.txt" in names:
        score += 1
    return (score, depth)


def _find_payload_root(extracted: Path) -> tuple[Path, int]:
    best: tuple[int, int, Path] | None = None
    stack: list[tuple[Path, int]] = [(extracted, 0)]
    visited = 0
    while stack and visited < 4000:
        cur, depth = stack.pop()
        visited += 1
        score, dep = _dir_score(cur, depth)
        if score > 0 and (best is None or (score, dep) > (best[0], best[1])):
            best = (score, dep, cur)
        if depth >= 6:
            continue
        try:
            for child in cur.iterdir():
                if child.is_dir() and child.name.lower() not in SKIP_DIR_NAMES:
                    stack.append((child, depth + 1))
        except OSError:
            pass
    if not best:
        raise FixError(
            "Couldn't find anything to apply inside that zip. Expected the Online-Fix files "
            "(steam_api64.dll, valheim_data\\plugins, winhttp.dll, BepInEx or valheim_data\\managed)."
        )
    return best[2], best[0]


# ------------------------------------------------------------------ copy engine

class _Ctx:
    def __init__(self, server_dir: Path, data_dir_name: str, log, should_cancel):
        self.server_dir = server_dir
        self.data_dir_name = data_dir_name
        self.log = log
        self.should_cancel = should_cancel
        self.report: list[str] = []
        self.copied = 0
        self.new = 0
        self.replaced = 0
        self.backed_up = 0
        self.skipped: list[str] = []
        self.orig_files: set[str] = set()

    def note(self, line: str) -> None:
        self.report.append(line)
        self.log("[fix] " + line)

    def skip(self, rel: str, why: str) -> None:
        self.skipped.append(rel)
        self.note(f"skipped {rel} ({why})")


def _rel(ctx: _Ctx, path: Path) -> str:
    try:
        return str(path.relative_to(ctx.server_dir))
    except ValueError:
        return str(path)


def _copy_file(src: Path, dst: Path, ctx: _Ctx) -> None:
    _check_cancel(ctx.should_cancel)
    if dst.name.lower() == SERVER_EXE:
        ctx.skip(_rel(ctx, dst), "the SteamCMD server executable is never replaced")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    existed = dst.exists()
    if existed:
        if dst.is_dir():
            ctx.skip(_rel(ctx, dst), "a folder is in the way")
            return
        orig = dst.with_name(dst.name + ".orig")
        if not orig.exists():
            shutil.copy2(dst, orig)
            ctx.orig_files.add(str(orig))
            ctx.backed_up += 1
        shutil.copy2(src, dst)
        ctx.replaced += 1
        ctx.copied += 1
        ctx.note(f"replaced {_rel(ctx, dst)} (backup: {dst.name}.orig)")
    else:
        shutil.copy2(src, dst)
        ctx.copied += 1
        ctx.new += 1
        ctx.note(f"copied   {_rel(ctx, dst)}")


def _copy_tree(src_dir: Path, dst_dir: Path, ctx: _Ctx, prefix: str = "") -> None:
    for root, dirs, files in os.walk(src_dir):
        _check_cancel(ctx.should_cancel)
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIR_NAMES]
        for fname in files:
            src = Path(root) / fname
            rel_parent = Path(root).relative_to(src_dir)
            dst = dst_dir / rel_parent / fname
            if fname.lower().endswith(".zip"):
                continue
            _copy_file(src, dst, ctx)


def _plugin_target_dirs(server_dir: Path, data_dir_name: str) -> list[Path]:
    targets = [server_dir / data_dir_name / "Plugins"]
    for mirror in MIRROR_DATA_NAMES:
        targets.append(server_dir / mirror / "Plugins")
    # Drop duplicates case-insensitively while keeping the real server folder first.
    seen = set()
    out = []
    for t in targets:
        key = str(t).lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def _copy_plugin_file(src: Path, ctx: _Ctx) -> None:
    """Copies one plugin file next to every server data mirror (+ root for steam_api)."""
    for target_dir in _plugin_target_dirs(ctx.server_dir, ctx.data_dir_name):
        _copy_file(src, target_dir / src.name, ctx)
    if src.name.lower().startswith("steam_api") and src.suffix.lower() == ".dll":
        # The fix's steam_api64.dll also sits next to the server exe.
        _copy_file(src, ctx.server_dir / src.name, ctx)


def _copy_plugins_dir(src: Path, ctx: _Ctx) -> None:
    for root, dirs, files in os.walk(src):
        _check_cancel(ctx.should_cancel)
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIR_NAMES]
        for fname in files:
            if fname.lower().endswith(".zip"):
                continue
            _copy_plugin_file(Path(root) / fname, ctx)


def _apply_data_dir(src: Path, ctx: _Ctx) -> None:
    for child in sorted(src.iterdir(), key=lambda e: e.name.lower()):
        _check_cancel(ctx.should_cancel)
        lname = child.name.lower()
        if child.is_dir():
            if lname == "managed":
                _copy_tree(child, ctx.server_dir / ctx.data_dir_name / "Managed", ctx)
            elif lname == "plugins":
                _copy_plugins_dir(child, ctx)
            elif lname in ROOT_DIRS or lname == "steam_settings":
                _copy_tree(child, ctx.server_dir / child.name, ctx)
            else:
                _copy_tree(child, ctx.server_dir / "valheim_Data" / child.name, ctx)
        else:
            _apply_loose_file(child, ctx)


def _apply_loose_file(src: Path, ctx: _Ctx) -> None:
    lname = src.name.lower()
    ext = src.suffix.lower()
    if lname.startswith("steam_api") and ext == ".dll":
        _copy_plugin_file(src, ctx)
    elif lname == "steam_appid.txt":
        ctx.note(f"left steam_appid.txt alone (archive copy: {src.read_text(errors='replace').strip()[:20]})")
    elif lname == SERVER_EXE:
        ctx.skip(src.name, "the SteamCMD server executable is never replaced")
    # dlllist.txt is the manifest the Online-Fix winmm.dll loader reads from the
    # server root ("Failed to open dlllist.txt for reading" without it).
    elif lname in ("winhttp.dll", "doorstop_config.ini", "doorstop_config.json", "changelog.txt", "version.dll", "dlllist.txt") or ext == ".dll":
        _copy_file(src, ctx.server_dir / src.name, ctx)
    elif ext in JUNK_EXT:
        ctx.skip(src.name, "not a fix file")
    else:
        _copy_file(src, ctx.server_dir / src.name, ctx)


def _apply_payload(root: Path, ctx: _Ctx) -> None:
    for entry in sorted(root.iterdir(), key=lambda e: e.name.lower()):
        _check_cancel(ctx.should_cancel)
        lname = entry.name.lower()
        if entry.is_dir():
            if lname in DATA_ALIASES:
                _apply_data_dir(entry, ctx)
            elif lname == "managed":
                _copy_tree(entry, ctx.server_dir / ctx.data_dir_name / "Managed", ctx)
            elif lname == "plugins":
                _copy_plugins_dir(entry, ctx)
            elif lname in ROOT_DIRS:
                _copy_tree(entry, ctx.server_dir / entry.name, ctx)
            elif lname == "steam_settings":
                _copy_tree(entry, ctx.server_dir / entry.name, ctx)
            else:
                ctx.skip(entry.name + "/", "unrecognised folder")
        else:
            _apply_loose_file(entry, ctx)


# ------------------------------------------------------------------ layout

def _is_reparse(link: Path) -> bool:
    return os.path.isjunction(link) or os.path.islink(link)


def _reparse_target(link: Path) -> str:
    try:
        return os.readlink(link)
    except OSError:
        return ""


def _same_copy(src: Path, dst: Path) -> bool:
    try:
        a = src.stat()
        b = dst.stat()
    except OSError:
        return False
    return a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns


def _has_foreign_entries(link: Path, target: Path) -> bool:
    """True when the real folder holds entries that are not in target."""
    for root, dirs, files in os.walk(link):
        rel = Path(root).relative_to(link)
        for name in dirs + files:
            if not (target / rel / name).exists():
                return True
    return False


def _sync_managed_tree(link: Path, target: Path, ctx: _Ctx) -> tuple[int, int]:
    """Mirror target into link using hard links, refreshing changed files.

    Returns (new_links, refreshed_links). Hard links are the default because
    both folders always live on the server's volume; a copy is used only when
    the filesystem refuses links.
    """
    linked = 0
    refreshed = 0
    fallback_error = ""
    for root, dirs, files in os.walk(target):
        _check_cancel(ctx.should_cancel)
        dirs[:] = sorted(dirs, key=str.lower)
        rel = Path(root).relative_to(target)
        dst_root = link / rel
        try:
            dst_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise FixError(f"Could not create {dst_root}: {exc}") from exc
        for fname in sorted(files, key=str.lower):
            src = Path(root) / fname
            dst = dst_root / fname
            existed = False
            try:
                if dst.exists() or dst.is_symlink():
                    if dst.is_dir():
                        raise OSError("a folder is in the way")
                    if os.path.samefile(src, dst) or _same_copy(src, dst):
                        continue
                    dst.unlink()
                    existed = True
                try:
                    os.link(src, dst)
                except OSError as exc:
                    fallback_error = fallback_error or str(exc)
                    shutil.copy2(src, dst)
            except OSError as exc:
                raise FixError(f"Could not prepare {dst}: {exc}") from exc
            if existed:
                refreshed += 1
            else:
                linked += 1
    if fallback_error:
        ctx.note(f"copied valheim_Data\\Managed files (hard links unavailable: {fallback_error})")
    return linked, refreshed


def _ensure_managed_layout(link: Path, target: Path, ctx: _Ctx) -> bool:
    """Make valheim_Data\\Managed a real folder of hard links to target's files.

    Online-Fix's loader opens <server>\\valheim_Data\\Managed\\*.dll even though
    the assemblies live in valheim_server_Data\\Managed. Earlier builds used a
    directory junction here, but processes started by the installer inherit
    RedirectionGuard, which refuses junctions created by non-admin users. A
    real folder of hard links has no reparse point, so those processes resolve
    the DLLs normally. Old junctions/symlinks are converted in place.
    """
    if not target.is_dir():
        raise FixError(f"Could not find {target} in the server folder. Install the dedicated server files first.")
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FixError(f"Could not create {link.parent}: {exc}") from exc
    changed = False
    if _is_reparse(link):
        current = _reparse_target(link)
        try:
            os.rmdir(link)
        except OSError:
            try:
                link.unlink()
            except OSError as exc:
                raise FixError(f"Could not replace the old valheim_Data\\Managed link: {exc}") from exc
        ctx.note(f"replaced junction valheim_Data\\Managed (was -> {current or 'unknown'})")
        changed = True
    elif link.exists() and not link.is_dir():
        try:
            link.unlink()
        except OSError as exc:
            raise FixError(f"Could not prepare valheim_Data\\Managed: {exc}") from exc
        ctx.note("removed file blocking valheim_Data\\Managed")
        changed = True
    elif link.is_dir() and _has_foreign_entries(link, target):
        moved = link.with_name(f"Managed.pre-link-{int(time.time())}")
        try:
            link.rename(moved)
        except OSError as exc:
            raise FixError(f"Could not move the old valheim_Data\\Managed folder aside: {exc}") from exc
        ctx.note(f"moved existing valheim_Data\\Managed aside to {moved.name}")
        changed = True
    try:
        link.mkdir(exist_ok=True)
    except OSError as exc:
        raise FixError(f"Could not create valheim_Data\\Managed: {exc}") from exc
    linked, refreshed = _sync_managed_tree(link, target, ctx)
    if linked or refreshed:
        changed = True
        ctx.note(
            f"linked valheim_Data\\Managed -> {ctx.data_dir_name}\\Managed "
            f"({linked} new, {refreshed} refreshed)"
        )
    elif not changed:
        ctx.note(f"valheim_Data\\Managed already linked -> {ctx.data_dir_name}\\Managed")
    return changed


def _ensure_appid(server_dir: Path, ctx: _Ctx) -> None:
    appid = server_dir / "steam_appid.txt"
    try:
        current = appid.read_text(encoding="utf-8", errors="replace").strip() if appid.exists() else ""
    except OSError:
        current = ""
    if current != APP_ID:
        appid.write_text(APP_ID, encoding="utf-8")
        ctx.note(f"steam_appid.txt = {APP_ID}")
    else:
        ctx.note(f"steam_appid.txt already {APP_ID}")


def find_data_dir(server_dir: Path) -> str:
    if server_dir.is_dir():
        for entry in server_dir.iterdir():
            if entry.is_dir() and entry.name.lower() == DEFAULT_DATA_DIR.lower():
                return entry.name
    return DEFAULT_DATA_DIR


def repair_layout(server_dir: str | Path, log=None) -> bool:
    """Keep the valheim_Data\\Managed folder linked to the real Managed files.

    Acts when the server's Managed folder exists and either the Online-Fix
    alias folder (valheim_Data) or the loader manifest (dlllist.txt) is
    present. Converts old junctions, recreates missing links and refreshes
    hard links that point at outdated files. Returns True when it changed
    anything.
    """
    log = log or _noop
    server_dir = Path(server_dir)
    alias_dir = server_dir / "valheim_Data"
    data_dir_name = find_data_dir(server_dir)
    target = server_dir / data_dir_name / "Managed"
    if not target.is_dir():
        return False
    if not alias_dir.is_dir() and not (server_dir / "dlllist.txt").is_file():
        return False
    ctx = _Ctx(server_dir, data_dir_name, log, None)
    return _ensure_managed_layout(alias_dir / "Managed", target, ctx)


# ------------------------------------------------------------------ pre-check


def precheck_zip(zip_path: str | Path) -> str | None:
    """Cheap sanity check before downloading/installing anything heavy.

    Returns an error message string, or None when the archive looks usable.
    """
    zip_path = Path(zip_path)
    if zip_path.suffix.lower() != ".zip":
        return "Pick the Online-Fix .zip file (not an extracted folder or another archive type)."
    if not zip_path.is_file():
        return f"Archive not found: {zip_path}"
    if not zipfile.is_zipfile(zip_path):
        return "That file is not a .zip archive. Pick the Online-Fix .zip file."
    markers = ("steam_api", "valheim_data", "valheim_server_data", "valheim_dedicated_data",
               "steam_appid.txt", "winhttp.dll", "doorstop_config", "bepinex")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > 60000:
                return "That zip has too many entries to be an Online-Fix package."
            if any(".." in i.filename.replace("\\", "/").split("/") for i in infos):
                return "That zip contains unsafe paths and was not opened."
            found_marker = False
            has_nested = False
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                total += max(0, info.file_size)
                low = info.filename.replace("\\", "/").lower()
                if low.endswith(".zip"):
                    has_nested = True
                base = low.rsplit("/", 1)[-1]
                if any(base.startswith(m) or f"/{m}" in low for m in markers):
                    found_marker = True
                    break
            if total > MAX_TOTAL_BYTES * 2:
                return "That zip expands to an unreasonable size and was not opened."
    except (zipfile.BadZipFile, OSError) as exc:
        return f"Could not read that archive: {exc}"
    if not found_marker and not has_nested:
        return ("That zip doesn't look like the Online-Fix Valheim package "
                "(expected steam_api64.dll, valheim_data\\plugins or valheim_data\\managed).")
    return None


# ------------------------------------------------------------------ entry point

def apply_fix_zip(server_dir: str | Path, zip_path: str | Path, log=None, should_cancel=None) -> dict:
    """Extracts zip_path and applies the Online-Fix layout to server_dir.

    Returns a report dict; raises FixError/FixCancelled on failure.
    """
    log = log or _noop
    server_dir = Path(server_dir)
    zip_path = Path(zip_path)
    if not server_dir.is_dir():
        raise FixError(f"Server folder does not exist: {server_dir}")
    if not (server_dir / SERVER_EXE).is_file():
        raise FixError("valheim_server.exe is missing — install the dedicated server files first.")
    if not zip_path.is_file():
        raise FixError(f"Fix archive not found: {zip_path}")
    if zip_path.suffix.lower() != ".zip":
        raise FixError("Pick the Online-Fix .zip file (not an extracted folder).")
    if not zipfile.is_zipfile(zip_path):
        raise FixError("That file is not a .zip archive. Pick the Online-Fix .zip file.")

    data_dir_name = find_data_dir(server_dir)
    if not (server_dir / data_dir_name).is_dir():
        raise FixError(f"{data_dir_name} was not found in {server_dir}. Is this really the dedicated server folder?")

    _check_cancel(should_cancel)
    started = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tmp_root = store.TMP_DIR / f"fix-{stamp}-{os.getpid()}"
    if tmp_root.exists():
        shutil.rmtree(tmp_root, ignore_errors=True)
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        log(f"[fix] Extracting {zip_path.name} ({zip_path.stat().st_size / (1024 * 1024):.2f} MB)…")
        nested = _extract_zip(zip_path, tmp_root, log, should_cancel)
        seen_archives = {zip_path.resolve()}
        for _level in range(2):
            next_nested: list[Path] = []
            for nz in nested:
                _check_cancel(should_cancel)
                if nz.name.lower() in ("onlinefix.zip",) or nz.suffix.lower() == ".zip":
                    try:
                        resolved = nz.resolve()
                    except OSError:
                        continue
                    if resolved in seen_archives:
                        continue
                    seen_archives.add(resolved)
                    sub = nz.with_name(nz.stem[:60] + "_unzipped")
                    sub.mkdir(parents=True, exist_ok=True)
                    log(f"[fix] Unpacking nested archive {nz.name}…")
                    try:
                        found = _extract_zip(nz, sub, log, should_cancel, depth=_level + 1)
                    except FixError as exc:
                        log(f"[fix] Nested archive skipped: {exc}")
                        continue
                    next_nested.extend(found)
            nested = next_nested

        payload, score = _find_payload_root(tmp_root)
        try:
            shown = str(payload.relative_to(tmp_root))
        except ValueError:
            shown = payload.name
        log(f"[fix] Payload folder: {shown or '.'} (match score {score})")

        ctx = _Ctx(server_dir, data_dir_name, log, should_cancel)
        ctx.note(f"source: {zip_path.name}")
        _apply_payload(payload, ctx)

        ctx.note("preparing Online-Fix layout…")
        _ensure_managed_layout(server_dir / "valheim_Data" / "Managed", server_dir / data_dir_name / "Managed", ctx)
        _ensure_appid(server_dir, ctx)

        if ctx.copied == 0:
            raise FixError(
                "The zip was opened but no files matched the Online-Fix server layout "
                "(expected steam_api64.dll / valheim_data\\plugins / valheim_data\\managed). "
                "Pick the Online-Fix .zip for Valheim."
            )

        summary = (
            f"Done in {time.time() - started:.1f}s — {ctx.copied} files copied "
            f"({ctx.new} new, {ctx.replaced} replaced), {ctx.backed_up} original(s) kept as .orig, "
            f"{len(ctx.skipped)} skipped."
        )
        ctx.note(summary)
        return {
            "ok": True,
            "when": int(time.time() * 1000),
            "report": ctx.report,
            "copied": ctx.copied,
            "new": ctx.new,
            "replaced": ctx.replaced,
            "backedUp": ctx.backed_up,
            "skipped": ctx.skipped,
            "payload": shown,
            "steamAppId": APP_ID,
            "summary": summary,
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
