import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vb import fixer, playit, server, steamcmd_tool, store  # noqa: E402
from vb.server import Manager  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE_SERVER = FIXTURES / "fake_server.exe"
FAKE_STEAMCMD = FIXTURES / "fake_steamcmd.exe"


def make_zip(path: Path, entries: dict) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            if isinstance(data, str):
                data = data.encode("utf-8")
            zf.writestr(name, data)
    return path


def make_junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
                         capture_output=True, text=True, errors="replace")
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "").strip() or f"mklink exit {res.returncode}")


def install_fake_server(sdir: Path) -> Path:
    (sdir / "valheim_server_Data" / "Managed").mkdir(parents=True, exist_ok=True)
    (sdir / "valheim_server_Data" / "Plugins").mkdir(parents=True, exist_ok=True)
    (sdir / "valheim_server_Data" / "Managed" / "Assembly-CSharp.dll").write_text("original-managed", encoding="utf-8")
    (sdir / "valheim_server_Data" / "Plugins" / "orig_plugin.txt").write_text("original-plugin", encoding="utf-8")
    exe = sdir / "valheim_server.exe"
    exe.write_bytes(FAKE_SERVER.read_bytes())
    return exe


def free_port_base() -> int:
    for base in range(31000, 39000, 11):
        socks = []
        ok = True
        for p in (base, base + 1, base + 2):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind(("0.0.0.0", p))
                socks.append(s)
            except OSError:
                ok = False
                break
        for s in socks:
            s.close()
        if ok:
            return base
    raise RuntimeError("no free UDP port block")


def wait_until(pred, timeout=8.0, label="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {label}")


class Sandbox(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vb-test-")
        self.tmp = Path(self._tmp.name)
        self.data = self.tmp / "data"
        self._patches = []
        self._patch(store, "DATA_DIR", self.data)
        self._patch(store, "CONFIG_FILE", self.data / "config.json")
        self._patch(store, "INSTANCES_DIR", self.data / "instances")
        self._patch(store, "BACKUPS_DIR", self.data / "backups")
        self._patch(store, "STEAMCMD_DIR", self.data / "steamcmd")
        self._patch(store, "TMP_DIR", self.data / "tmp")
        store.load()

    def _patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self._patches.append(p)

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()


# ---------------------------------------------------------------------- store
class StoreTests(Sandbox):
    def test_profile_crud(self):
        p = store.create("Alpha")
        self.assertTrue(p["id"].startswith("p_"))
        self.assertEqual(p["password"], "valheim")
        self.assertEqual(p["tunnelAuto"], True)
        p2 = store.update(p["id"], {"serverName": "My Realm", "port": 2457, "tunnelAuto": False})
        self.assertEqual(p2["serverName"], "My Realm")
        self.assertEqual(p2["port"], 2457)
        self.assertFalse(p2["tunnelAuto"])
        store.load()
        got = store.get(p["id"])
        self.assertEqual(got["serverName"], "My Realm")
        self.assertEqual(got["tunnelAuto"], False)
        self.assertTrue(store.remove(p["id"]))
        self.assertEqual(store.list_profiles(), [])
        # a corrupted config falls back to an empty profile list
        store.CONFIG_FILE.write_text("{not json", encoding="utf-8")
        store.load()
        self.assertEqual(store.list_profiles(), [])

    def test_validation(self):
        p = store.create("v")
        sdir = self.tmp / "srv"
        install_fake_server(sdir)
        store.update(p["id"], {"serverDir": str(sdir)})
        self.assertEqual(store.validate_for_start(store.get(p["id"])), [])
        store.update(p["id"], {"worldName": "bad world", "password": "abc", "port": 80})
        errs = store.validate_for_start({**store.get(p["id"]), "port": 80})
        self.assertEqual(len(errs), 3)
        errs = store.validate_for_start({**store.get(p["id"]), "worldName": "Good_World-2",
                                         "password": "secret", "port": 2456})
        self.assertEqual(errs, [])
        store.update(p["id"], {"worldName": "Good_World-2", "password": "secret", "port": 2456, "serverDir": str(self.tmp / "nope")})
        errs = store.validate_for_start(store.get(p["id"]))
        self.assertEqual(len(errs), 1)
        self.assertIn("valheim_server.exe", errs[0])

    def test_backups(self):
        p = store.create("b")
        sdir = self.tmp / "save"
        (sdir / "worlds_local").mkdir(parents=True)
        (sdir / "worlds_local" / "Dedicated.db").write_text("v1", encoding="utf-8")
        (sdir / "adminlist.txt").write_text("admin", encoding="utf-8")
        store.update(p["id"], {"savedir": str(sdir)})
        p = store.get(p["id"])
        m1 = store.create_backup(p, "manual")
        (sdir / "worlds_local" / "Dedicated.db").write_text("v2", encoding="utf-8")
        m2 = store.create_backup(p, "pre-start")
        self.assertNotEqual(m1["name"], m2["name"])
        items = store.list_backups(p)
        self.assertEqual(len(items), 2)
        self.assertEqual({b["reason"] for b in items}, {"manual", "pre-start"})
        res = store.restore_backup(p, m1["name"])
        self.assertTrue(res["safetyBackup"])
        self.assertEqual((sdir / "worlds_local" / "Dedicated.db").read_text(encoding="utf-8"), "v1")
        self.assertEqual(len(store.list_backups(p)), 3)
        removed = store.prune_backups(p, 2)
        self.assertEqual(removed, 1)
        self.assertTrue(store.delete_backup(p, store.list_backups(p)[0]["name"]))
        with self.assertRaises(RuntimeError):
            store.restore_backup(p, "../evil")
        empty = store.create("empty")
        with self.assertRaises(RuntimeError):
            store.create_backup(empty, "manual")


# ---------------------------------------------------------------------- fixer
class FixerTests(Sandbox):
    def _server(self) -> Path:
        sdir = self.tmp / "srv"
        install_fake_server(sdir)
        return sdir

    def test_flat_onlinefix_zip(self):
        sdir = self._server()
        exe_before = (sdir / "valheim_server.exe").read_bytes()
        (sdir / "steam_api64.dll").write_text("old-api", encoding="utf-8")
        z = make_zip(self.tmp / "OnlineFix.zip", {
            "valheim_data/managed/Assembly-CSharp.dll": "patched-managed",
            "valheim_data/plugins/BepInEx.dll": "bepinex-dll",
            "steam_api64.dll": "new-steam-api",
            "winhttp.dll": "doorstop",
            "doorstop_config.ini": "[Doorstop]",
            "steam_appid.txt": "12345",
            "dlllist.txt": "OnlineFix64.dll\nCustom.dll\n",
            "valheim_server.exe": "EVIL-EXE",
            "readme.txt": "junk text",
        })
        self.assertIsNone(fixer.precheck_zip(z))
        logs = []
        report = fixer.apply_fix_zip(sdir, z, log=logs.append)
        self.assertTrue(report["ok"])
        self.assertGreaterEqual(report["copied"], 5)
        self.assertEqual((sdir / "valheim_server.exe").read_bytes(), exe_before)
        managed = sdir / "valheim_server_Data" / "Managed"
        self.assertEqual((managed / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "patched-managed")
        self.assertEqual((managed / "Assembly-CSharp.dll.orig").read_text(encoding="utf-8"), "original-managed")
        for base in (sdir / "valheim_server_Data" / "Plugins", sdir / "valheim_Data" / "Plugins", sdir / "valheim_dedicated_data" / "Plugins"):
            self.assertEqual((base / "BepInEx.dll").read_text(encoding="utf-8"), "bepinex-dll", base)
        self.assertEqual((sdir / "steam_api64.dll").read_text(encoding="utf-8"), "new-steam-api")
        self.assertEqual((sdir / "steam_api64.dll.orig").read_text(encoding="utf-8"), "old-api")
        self.assertEqual((sdir / "winhttp.dll").read_text(encoding="utf-8"), "doorstop")
        self.assertTrue((sdir / "doorstop_config.ini").is_file())
        self.assertEqual((sdir / "steam_appid.txt").read_text(encoding="utf-8"), "892970")
        # the Online-Fix loader manifest must reach the server root (winmm.dll reads it)
        self.assertEqual((sdir / "dlllist.txt").read_text(encoding="utf-8"), "OnlineFix64.dll\nCustom.dll\n")
        self.assertFalse((sdir / "readme.txt").exists())
        link = sdir / "valheim_Data" / "Managed"
        self.assertFalse(os.path.isjunction(link), "Managed must be a real folder, not a junction")
        self.assertTrue(link.is_dir())
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", managed / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "patched-managed")
        self.assertTrue(any("linked valheim_Data\\Managed" in ln for ln in report["report"]))

    def test_wrapped_alias_and_mirrors(self):
        sdir = self._server()
        z = make_zip(self.tmp / "fix.zip", {
            "OnlineFix/Valheim/valheim_dedicated_data/managed/X.dll": "m",
            "OnlineFix/Valheim/valheim_dedicated_data/plugins/P.dll": "p",
            "OnlineFix/Valheim/steam_api64.dll": "api",
            "OnlineFix/Valheim/BepInEx/core/BepInEx.dll": "core",
            "__MACOSX/OnlineFix/._junk": "x",
        })
        report = fixer.apply_fix_zip(sdir, z)
        self.assertTrue(report["ok"])
        self.assertEqual((sdir / "valheim_server_Data" / "Managed" / "X.dll").read_text(encoding="utf-8"), "m")
        for base in (sdir / "valheim_server_Data" / "Plugins", sdir / "valheim_Data" / "Plugins", sdir / "valheim_dedicated_data" / "Plugins"):
            self.assertEqual((base / "P.dll").read_text(encoding="utf-8"), "p", base)
        self.assertEqual((sdir / "steam_api64.dll").read_text(encoding="utf-8"), "api")
        self.assertEqual((sdir / "BepInEx" / "core" / "BepInEx.dll").read_text(encoding="utf-8"), "core")
        link = sdir / "valheim_Data" / "Managed"
        target = sdir / "valheim_server_Data" / "Managed"
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(link.is_dir())
        self.assertTrue(os.path.samefile(link / "X.dll", target / "X.dll"))
        self.assertFalse((sdir / "__MACOSX").exists())

    def test_repair_layout_creates_and_refreshes_managed_links(self):
        sdir = self._server()
        logs = []
        # without valheim_Data nothing happens
        self.assertFalse(fixer.repair_layout(sdir, log=logs.append))
        self.assertFalse((sdir / "valheim_Data").exists())
        # missing Managed folder in an existing alias folder is created as links
        (sdir / "valheim_Data").mkdir()
        self.assertTrue(fixer.repair_layout(sdir, log=logs.append))
        link = sdir / "valheim_Data" / "Managed"
        target = sdir / "valheim_server_Data" / "Managed"
        self.assertTrue(link.is_dir())
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "original-managed")
        self.assertFalse(fixer.repair_layout(sdir, log=logs.append))
        # a new file in the real Managed folder appears in the alias folder
        (target / "New.dll").write_text("new", encoding="utf-8")
        self.assertTrue(fixer.repair_layout(sdir, log=logs.append))
        self.assertTrue(os.path.samefile(link / "New.dll", target / "New.dll"))
        self.assertFalse(fixer.repair_layout(sdir, log=logs.append))
        # SteamCMD replaces files with new ones; the stale hard link is refreshed
        staged = target / "Assembly-CSharp.dll.new"
        staged.write_text("updated-managed", encoding="utf-8")
        os.replace(staged, target / "Assembly-CSharp.dll")
        self.assertTrue(fixer.repair_layout(sdir, log=logs.append))
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "updated-managed")
        self.assertFalse(fixer.repair_layout(sdir, log=logs.append))

    def test_repair_layout_converts_junction_to_linked_folder(self):
        sdir = self._server()
        logs = []
        link = sdir / "valheim_Data" / "Managed"
        target = sdir / "valheim_server_Data" / "Managed"
        # a junction pointing at another folder is replaced
        stale = self.tmp / "old-place" / "Managed"
        stale.mkdir(parents=True)
        (stale / "Old.dll").write_text("old", encoding="utf-8")
        make_junction(link, stale)
        self.assertTrue(os.path.isjunction(link))
        self.assertTrue(fixer.repair_layout(sdir, log=logs.append))
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(link.is_dir())
        self.assertFalse((link / "Old.dll").exists())
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "original-managed")
        self.assertTrue(any("replaced junction" in ln for ln in logs))
        self.assertFalse(fixer.repair_layout(sdir, log=logs.append))
        # a broken junction is replaced as well
        for child in link.iterdir():
            child.unlink()
        link.rmdir()
        make_junction(link, self.tmp / "gone" / "Managed")
        self.assertTrue(os.path.isjunction(link))
        self.assertTrue(fixer.repair_layout(sdir, log=logs.append))
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "original-managed")

    def test_repair_layout_recreates_missing_alias_folder(self):
        sdir = self._server()
        (sdir / "dlllist.txt").write_text("Custom.net", encoding="utf-8")
        self.assertTrue(fixer.repair_layout(sdir))
        link = sdir / "valheim_Data" / "Managed"
        target = sdir / "valheim_server_Data" / "Managed"
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "original-managed")
        self.assertFalse(fixer.repair_layout(sdir))

    def test_apply_fix_replaces_stale_junction(self):
        sdir = self._server()
        (sdir / "valheim_Data").mkdir()
        old = self.tmp / "old-managed"
        old.mkdir()
        (old / "Old.dll").write_text("old", encoding="utf-8")
        link = sdir / "valheim_Data" / "Managed"
        make_junction(link, old)
        z = make_zip(self.tmp / "fix.zip", {"valheim_data/plugins/P.dll": "p"})
        report = fixer.apply_fix_zip(sdir, z)
        self.assertTrue(report["ok"])
        target = sdir / "valheim_server_Data" / "Managed"
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(link.is_dir())
        self.assertFalse((link / "Old.dll").exists())
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertTrue(any("replaced junction" in ln for ln in report["report"]))
        self.assertTrue((sdir / "valheim_Data" / "Plugins" / "P.dll").is_file())
        self.assertEqual((link / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "original-managed")

    def test_nested_zip(self):
        inner_path = self.tmp / "inner.zip"
        make_zip(inner_path, {
            "valheim_data/plugins/Nested.dll": "nested-plugin",
            "valheim_data/managed/N.dll": "nested-managed",
            "winhttp.dll": "nested-winhttp",
        })
        z = make_zip(self.tmp / "outer.zip", {"Online-Fix.zip": inner_path.read_bytes()})
        sdir = self._server()
        report = fixer.apply_fix_zip(sdir, z)
        self.assertTrue(report["ok"])
        self.assertEqual((sdir / "valheim_server_Data" / "Plugins" / "Nested.dll").read_text(encoding="utf-8"), "nested-plugin")
        self.assertEqual((sdir / "valheim_server_Data" / "Managed" / "N.dll").read_text(encoding="utf-8"), "nested-managed")
        self.assertEqual((sdir / "winhttp.dll").read_text(encoding="utf-8"), "nested-winhttp")

    def test_rejections_and_cancel(self):
        sdir = self._server()
        junk = make_zip(self.tmp / "junk.zip", {"photos/cat.jpg": "x", "notes.txt": "y"})
        self.assertIsNotNone(fixer.precheck_zip(junk))
        with self.assertRaises(fixer.FixError):
            fixer.apply_fix_zip(sdir, junk)
        notzip = self.tmp / "notzip.zip"
        notzip.write_text("hello", encoding="utf-8")
        self.assertIsNotNone(fixer.precheck_zip(notzip))
        txt = self.tmp / "file.txt"
        txt.write_text("hi", encoding="utf-8")
        self.assertIsNotNone(fixer.precheck_zip(txt))
        trav = self.tmp / "trav.zip"
        with zipfile.ZipFile(trav, "w") as zf:
            zf.writestr("../evil.txt", "boom")
            zf.writestr("steam_api64.dll", "x")
        self.assertIn("unsafe", fixer.precheck_zip(trav) or "")
        good = make_zip(self.tmp / "good.zip", {
            "valheim_data/plugins/A.dll": "a",
            "valheim_data/plugins/B.dll": "b",
        })
        with self.assertRaises(fixer.FixCancelled):
            fixer.apply_fix_zip(sdir, good, should_cancel=lambda: True)
        self.assertFalse(os.path.isjunction(sdir / "valheim_Data" / "Managed"))
        empty_dir = self.tmp / "not-a-server"
        empty_dir.mkdir()
        with self.assertRaises(fixer.FixError):
            fixer.apply_fix_zip(empty_dir, good)


# ---------------------------------------------------------------------- steamcmd
class SteamCmdTests(Sandbox):
    def test_build_install_args(self):
        args = steamcmd_tool.build_install_args(r"C:\Games\VB Server", "default_old")
        self.assertEqual(args[:2], ["+force_install_dir", r"C:\Games\VB Server"])
        self.assertIn("+login", args)
        self.assertEqual(args[args.index("+login") + 1], "anonymous")
        i = args.index("+app_update")
        self.assertEqual(args[i + 1], "896660")
        self.assertEqual(args[i + 2], "-beta")
        self.assertEqual(args[i + 3], "default_old")
        self.assertEqual(args[-2:], ["validate", "+quit"])
        no_beta = steamcmd_tool.build_install_args(r"C:\x", "")
        self.assertNotIn("-beta", no_beta)
        argv = steamcmd_tool.run_install(r"C:\sc\steamcmd.exe", r"C:\x", "default_old")
        self.assertEqual(argv[0], r"C:\sc\steamcmd.exe")
        self.assertIn("896660", argv)

    def test_find_steamcmd(self):
        self.assertEqual(steamcmd_tool.find_steamcmd({"steamcmdPath": str(FAKE_STEAMCMD)}), str(FAKE_STEAMCMD))
        self.assertIsNone(steamcmd_tool.find_steamcmd({"steamcmdPath": str(self.tmp / "missing.exe")}))

    def test_bootstrap_retries_self_update(self):
        calls = []
        results = [7, 0]

        def fake_run(args, cwd, log=None, should_cancel=None, on_proc=None):
            calls.append((list(args), str(cwd)))
            return results.pop(0), "ILocalize::AddFile() failed"

        with mock.patch.object(steamcmd_tool, "run_streamed", fake_run):
            rc = steamcmd_tool.bootstrap_steamcmd(r"C:\sc\steamcmd.exe", attempts=3)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], [r"C:\sc\steamcmd.exe", "+quit"])
        self.assertEqual(calls[0][1], r"C:\sc")
        # never ready → returns the last code after the attempts are used up
        calls.clear()
        with mock.patch.object(steamcmd_tool, "run_streamed", lambda *a, **k: (calls.append(1) or 7, "boom")):
            self.assertEqual(steamcmd_tool.bootstrap_steamcmd("x.exe", attempts=2), 7)
        self.assertEqual(len(calls), 2)
        # cancellation stops before running anything
        with mock.patch.object(steamcmd_tool, "run_streamed", lambda *a, **k: (calls.append(2) or 0, "")):
            self.assertEqual(steamcmd_tool.bootstrap_steamcmd("x.exe", should_cancel=lambda: True), -1)
        self.assertEqual(len(calls), 2)


# ---------------------------------------------------------------------- playit
class PlayitTests(Sandbox):
    def test_api_call(self):
        seen = {}

        def fake_post(url, payload, headers, timeout):
            seen["url"] = url
            seen["payload"] = payload
            seen["headers"] = headers
            return 200, {"status": "success", "data": {"agent_id": "a1"}}

        with mock.patch.object(playit, "_http_post", fake_post):
            data = playit.api_call("/v1/agents/rundata", {"x": 1}, secret="abc123")
        self.assertEqual(data, {"agent_id": "a1"})
        self.assertEqual(seen["url"], "https://api.playit.gg/v1/agents/rundata")
        self.assertEqual(seen["headers"]["Authorization"], "Agent-Key abc123")
        self.assertEqual(seen["headers"]["User-Agent"], playit.CLIENT_VERSION)
        with mock.patch.object(playit, "_http_post", lambda *a: (200, {"status": "fail", "data": "AgentOverLimit"})):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.api_call("/tunnels/create", {}, secret="abc")
        self.assertEqual(cm.exception.code, "AgentOverLimit")
        with mock.patch.object(playit, "_http_post", lambda *a: (429, {})):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.api_call("/x")
        self.assertEqual(cm.exception.code, "TooManyRequests")
        with mock.patch.object(playit, "_http_post", side_effect=OSError("offline")):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.api_call("/x")
        self.assertEqual(cm.exception.code, "NetworkError")

    def test_claim_code_and_url(self):
        code = playit.generate_claim_code()
        self.assertEqual(len(code), 10)
        int(code, 16)
        self.assertEqual(playit.claim_url(code), f"https://playit.gg/claim/{code}")

    def test_wait_for_claim(self):
        states = ["WaitingForUserVisit", "WaitingForUser", "UserAccepted"]

        def fake_setup(code):
            return states.pop(0) if len(states) > 1 else "UserAccepted"

        calls = []
        with mock.patch.object(playit, "claim_setup", fake_setup), \
                mock.patch.object(playit, "claim_exchange", lambda code: calls.append(code) or "deadbeef"):
            secret = playit.wait_for_claim("abc", interval=0.01, timeout=5)
        self.assertEqual(secret, "deadbeef")
        self.assertEqual(calls, ["abc"])
        with mock.patch.object(playit, "claim_setup", lambda code: "UserRejected"):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.wait_for_claim("abc", interval=0.01, timeout=5)
        self.assertEqual(cm.exception.code, "UserRejected")
        with mock.patch.object(playit, "claim_setup", lambda code: "WaitingForUserVisit"):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.wait_for_claim("abc", should_cancel=lambda: True, interval=0.01, timeout=5)
        self.assertEqual(cm.exception.code, "Cancelled")

    def test_register_claim_before_opening_page(self):
        calls = []

        def flaky(code):
            calls.append(code)
            if len(calls) < 3:
                raise playit.PlayitError("NetworkError")
            return "WaitingForUserVisit"

        with mock.patch.object(playit, "claim_setup", flaky):
            self.assertEqual(playit.register_claim("abc", interval=0.01), "WaitingForUserVisit")
        self.assertEqual(calls, ["abc", "abc", "abc"])
        # non-network errors are raised immediately, no retry
        calls.clear()

        def expired(code):
            calls.append(code)
            raise playit.PlayitError("CodeExpired")

        with mock.patch.object(playit, "claim_setup", expired):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.register_claim("abc", interval=0.01)
        self.assertEqual(cm.exception.code, "CodeExpired")
        self.assertEqual(len(calls), 1)
        # gives up after the attempts
        with mock.patch.object(playit, "claim_setup", lambda code: (_ for _ in ()).throw(playit.PlayitError("NetworkError"))):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.register_claim("abc", attempts=2, interval=0.01)
        self.assertEqual(cm.exception.code, "NetworkError")

    def test_ensure_tunnel_create_and_wait(self):
        created = []
        state = {"n": 0}

        def fake_get(secret):
            state["n"] += 1
            if state["n"] < 3:
                return {"agent_id": "agent-1", "tunnels": [], "pending": []}
            return {"agent_id": "agent-1", "tunnels": [{
                "id": "t1", "tunnel_type": "valheim", "display_address": "vb.gl.at.ply.gg:2456",
                "agent_config": {"fields": [{"name": "local_port", "value": "2456"}]},
            }], "pending": []}

        def fake_create(secret, local_port, agent_id, tunnel_type="valheim", name=None, port_count=1, port_type="udp"):
            created.append({"secret": secret, "port": local_port, "agent": agent_id, "type": tunnel_type,
                            "name": name, "count": port_count, "port_type": port_type})
            return "t1"

        with mock.patch.object(playit, "get_run_data", fake_get), \
                mock.patch.object(playit, "create_tunnel", fake_create):
            t = playit.ensure_tunnel("sec", 2456, timeout=5, interval=0.01)
        self.assertEqual(t["display_address"], "vb.gl.at.ply.gg:2456")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["type"], "valheim")
        self.assertEqual(created[0]["port_type"], "udp")
        self.assertEqual(created[0]["count"], 1)
        self.assertEqual(created[0]["port"], 2456)
        self.assertEqual(created[0]["agent"], "agent-1")

    def test_ensure_tunnel_fallback_port_count(self):
        calls = []

        def fake_create(secret, local_port, agent_id, tunnel_type="valheim", name=None, port_count=1, port_type="udp"):
            calls.append(port_count)
            if port_count == 1 and len(calls) == 1:
                raise playit.PlayitError("PortCountNotAllowed")
            return "t1"

        state = {"n": 0}

        def fake_get(secret):
            state["n"] += 1
            if state["n"] < 2:
                return {"agent_id": "a", "tunnels": [], "pending": []}
            return {"agent_id": "a", "tunnels": [{"id": "t1", "tunnel_type": "valheim", "display_address": "x", "agent_config": {"fields": [{"name": "local_port", "value": "2456"}]}}], "pending": []}

        with mock.patch.object(playit, "get_run_data", fake_get), \
                mock.patch.object(playit, "create_tunnel", fake_create):
            t = playit.ensure_tunnel("sec", 2456, timeout=5, interval=0.01)
        self.assertEqual(t["display_address"], "x")
        self.assertEqual(calls, [1, 3])

    def test_ensure_tunnel_retries_transient_errors(self):
        state = {"get": 0, "create": 0}

        def flaky_get(secret):
            state["get"] += 1
            if state["get"] == 1:
                raise playit.PlayitError("NetworkError")
            if state["get"] == 2:
                raise playit.PlayitError("BadResponse")
            if state["create"] < 3:
                return {"agent_id": "a", "tunnels": [], "pending": []}
            return {"agent_id": "a", "tunnels": [{
                "id": "t1", "tunnel_type": "valheim", "display_address": "x",
                "agent_config": {"fields": [{"name": "local_port", "value": "2456"}]}}], "pending": []}

        def flaky_create(secret, local_port, agent_id, tunnel_type="valheim", name=None, port_count=1, port_type="udp"):
            state["create"] += 1
            if state["create"] == 1:
                raise playit.PlayitError("NetworkError")
            if state["create"] == 2:
                raise playit.PlayitError("TooManyRequests")
            return "t1"

        with mock.patch.object(playit, "get_run_data", flaky_get), \
                mock.patch.object(playit, "create_tunnel", flaky_create):
            t = playit.ensure_tunnel("sec", 2456, timeout=5, interval=0.01)
        self.assertEqual(t["display_address"], "x")
        self.assertEqual(state["create"], 3)
        self.assertEqual(state["get"], 6)

    def test_ensure_tunnel_transient_timeout_and_hard_errors(self):
        with mock.patch.object(playit, "get_run_data", side_effect=playit.PlayitError("NetworkError")):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.ensure_tunnel("sec", 2456, timeout=0.05, interval=0.01)
        self.assertEqual(cm.exception.code, "NetworkError")
        # a rejected key is not retried
        calls = []

        def bad_key(secret):
            calls.append(1)
            raise playit.PlayitError("InvalidAgentKey")

        with mock.patch.object(playit, "get_run_data", bad_key):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.ensure_tunnel("sec", 2456, timeout=5, interval=0.01)
        self.assertEqual(cm.exception.code, "InvalidAgentKey")
        self.assertEqual(len(calls), 1)

    def test_ensure_tunnel_disabled_and_agent_command(self):
        with mock.patch.object(playit, "get_run_data", lambda s: {"agent_id": "a", "tunnels": [{
                "id": "t1", "tunnel_type": "valheim", "display_address": "x",
                "disabled_reason": "TunnelDisabled",
                "agent_config": {"fields": [{"name": "local_port", "value": "2456"}]}}]}):
            with self.assertRaises(playit.PlayitError) as cm:
                playit.ensure_tunnel("sec", 2456, interval=0.01)
        self.assertEqual(cm.exception.code, "TunnelDisabled")
        cmd = playit.agent_command(r"C:\a\playitd.exe")
        self.assertEqual(cmd[0], r"C:\a\playitd.exe")
        self.assertIn("--secret-path", cmd)
        self.assertIn("--socket-path", cmd)
        self.assertIn("--log-path", cmd)
        self.assertEqual(playit.pick_agent_asset(), "playitd-windows-x86_64-signed.exe")
        self.assertEqual(playit.find_tunnel({"tunnels": [{"tunnel_type": "terraria", "agent_config": {"fields": [{"name": "local_port", "value": "2456"}]}}]}, 2456), None)

    def test_secret_roundtrip(self):
        self.assertIsNone(playit.load_secret())
        playit.save_secret("  abcdef  ")
        self.assertEqual(playit.load_secret(), "abcdef")
        playit.delete_secret()
        self.assertIsNone(playit.load_secret())


class StartScriptTests(Sandbox):
    def _profile(self, **patch):
        p = store.create("Script Test")
        store.update(p["id"], {"serverDir": str(self.tmp / "script-srv"), **patch})
        return store.get(p["id"])

    def test_render_start_script(self):
        p = self._profile(
            serverName='Bench "Srv" 100%',
            worldName="BenchWorld_1",
            password="secret123",
            port=24600,
            isPublic=False,
            crossplay=True,
            extraArgs="-preset hard -modifier 'combat hard'",
        )
        text = server.render_start_script(p)
        self.assertTrue(text.startswith("@echo off\r\n"))
        self.assertEqual(text.count("\r\n"), text.count("\n"), "must use CRLF only")
        self.assertIn("set SteamAppId=892970\r\n", text)
        self.assertIn('cd /d "%~dp0"\r\n', text)
        self.assertIn('-name "Bench \\"Srv\\" 100%%"', text)
        self.assertIn("-port 24600", text)
        self.assertIn('-world "BenchWorld_1"', text)
        self.assertIn('-password "secret123"', text)
        self.assertIn("-public 0", text)
        self.assertIn("-crossplay", text)
        self.assertIn("-preset hard -modifier \"combat hard\"", text)
        self.assertIn(f'-savedir "{store.resolve_savedir(p)}"', text)
        self.assertNotIn("-logFile", text)
        # public + no crossplay + no extra args
        p2 = self._profile(isPublic=True, crossplay=False, extraArgs="")
        text2 = server.render_start_script(p2)
        self.assertIn("-public 1", text2)
        self.assertNotIn("-crossplay", text2)
        self.assertTrue(text2.endswith("\r\n"))

    def test_read_write_backup_and_missing(self):
        p = self._profile()
        path = server.start_script_path(p)
        self.assertEqual(path.name, server.SCRIPT_NAME)
        self.assertEqual(path.parent, self.tmp / "script-srv")
        self.assertIsNone(server.read_start_script(p))
        res = server.write_start_script(p, "line1\nline2\n")
        self.assertEqual(res["path"], str(path))
        self.assertEqual(res["backup"], "")
        self.assertEqual(res["bytes"], len(b"line1\r\nline2\r\n"))
        self.assertEqual(path.read_bytes(), b"line1\r\nline2\r\n")
        self.assertFalse(path.with_name(path.name + ".tmp").exists())
        self.assertEqual(server.read_start_script(p), "line1\nline2\n")
        # editing keeps the previous version as .bak
        res = server.write_start_script(p, "line1\r\nline2 changed\r\n")
        self.assertEqual(res["backup"], server.SCRIPT_NAME + ".bak")
        bak = path.with_name(path.name + ".bak")
        self.assertEqual(bak.read_bytes(), b"line1\r\nline2\r\n")
        self.assertEqual(path.read_bytes(), b"line1\r\nline2 changed\r\n")
        self.assertEqual(res["bytes"], len(b"line1\r\nline2 changed\r\n"))
        self.assertEqual(server.read_start_script(p), "line1\nline2 changed\n")
        # identical content changes nothing and does not rewrite the backup
        bak.write_bytes(b"sentinel")
        res = server.write_start_script(p, "line1\nline2 changed")
        self.assertEqual(res["backup"], "")
        self.assertEqual(bak.read_bytes(), b"sentinel")
        # UTF-8 BOM and cp1252 fallback decode cleanly
        path.write_bytes(b"\xef\xbb\xbfline1\r\nline2\r\n")
        self.assertEqual(server.read_start_script(p), "line1\nline2\n")
        path.write_bytes(b"echo caf\xe9\r\n")
        self.assertEqual(server.read_start_script(p), "echo caf\u00e9\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
