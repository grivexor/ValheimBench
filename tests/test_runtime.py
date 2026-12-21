import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vb import fixer, playit, server, store  # noqa: E402
from vb.server import Manager  # noqa: E402


def make_zip(path: Path, entries: dict) -> Path:
    import zipfile
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return path


class Bench(unittest.TestCase):
    """Sandboxed store dirs + fast timing constants for lifecycle tests."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="vb-rt-")
        self.tmp = Path(self._tmp.name)
        data = self.tmp / "data"
        self._patches = []
        self._patch(store, "DATA_DIR", data)
        self._patch(store, "CONFIG_FILE", data / "config.json")
        self._patch(store, "INSTANCES_DIR", data / "instances")
        self._patch(store, "BACKUPS_DIR", data / "backups")
        self._patch(store, "STEAMCMD_DIR", data / "steamcmd")
        self._patch(store, "TMP_DIR", data / "tmp")
        self._patch(server, "RUNNING_DELAY", 0.4)
        self._patch(server, "STOP_SAVE_WAIT", 0.8)
        self._patch(server, "STOP_EXIT_WAIT", 3.0)
        self._patch(server, "STEAM_WAIT", 0.5)
        self._patch(server, "AGENT_STARTUP_CHECK", 0.3)
        self._patch(server, "RESTART_WINDOW", 60.0)
        store.load()
        self.events = []
        self.mgr = Manager(self.events.append)
        self.mgr.require_steam = False
        self.fixtures = Path(__file__).resolve().parent / "fixtures"
        fdir = self.fixtures  # noqa: F841 - keep path for helpers

    def _patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self._patches.append(p)

    def tearDown(self):
        try:
            self.mgr.shutdown()
        except Exception:
            pass
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def new_server(self, extra=None, start_delay=0.4) -> dict:
        p = store.create("Test")
        base = 32100
        for cand in range(32100, 36000, 7):
            if not server.busy_ports(cand):
                base = cand
                break
        sdir = self.tmp / "srv"
        if not (sdir / "valheim_server.exe").is_file():
            (sdir / "valheim_server_Data" / "Managed").mkdir(parents=True, exist_ok=True)
            (sdir / "valheim_server_Data" / "Plugins").mkdir(parents=True, exist_ok=True)
            (sdir / "valheim_server_Data" / "Managed" / "Assembly-CSharp.dll").write_text("orig", encoding="utf-8")
            (sdir / "valheim_server.exe").write_bytes((self.fixtures / "fake_server.exe").read_bytes())
        patch = {"serverDir": str(sdir), "port": base, "tunnelAuto": False, "worldName": "BenchWorld",
                 "serverName": "BenchName", "password": "secret12"}
        if extra:
            patch.update(extra)
        store.update(p["id"], patch)
        return store.get(p["id"])

    def wait(self, pred, timeout=12.0, label="condition"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pred():
                return
            time.sleep(0.04)
        raise AssertionError(f"timed out waiting for {label}")

    def lines(self, stream=None, contains=None):
        out = []
        for ev in self.events:
            if ev.get("type") != "log":
                continue
            if stream and ev.get("stream") != stream:
                continue
            if contains and contains not in ev.get("line", ""):
                continue
            out.append(ev["line"])
        return out


class ManagerTests(Bench):
    def test_start_send_command_and_graceful_stop(self):
        p = self.new_server()
        pid = p["id"]
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running")
        self.wait(lambda: any("Server started" in x for x in self.lines()), label="server output")
        # unique stdout line is not duplicated by the log-file tailer
        marker = [x for x in self.lines() if "VALHEIM_UNIQUE_STDOUT_MARKER" in x or "Valheim fake server stdout marker" in x]
        time.sleep(0.2)
        self.assertEqual(len(self.lines(contains="Valheim fake server stdout marker")), 1)
        arg_row = [x for x in self.lines(contains="valheim_server.exe") if "-nographics" in x]
        self.assertTrue(arg_row, "launch command line not logged")
        cmdline = arg_row[0]
        self.assertIn("-batchmode", cmdline)
        self.assertIn("-public 0", cmdline)
        self.assertNotIn("-crossplay", cmdline)
        self.assertIn("-savedir", cmdline)
        self.assertIn("-world BenchWorld", cmdline)
        self.assertIn("-password ********", cmdline)
        self.assertNotIn("secret12", cmdline)
        self.assertTrue(any("Server is running." in x for x in self.lines(stream="sys")))
        # console command goes to stdin
        self.assertTrue(self.mgr.send_command(pid, "save"))
        self.wait(lambda: any("World saved" in x for x in self.lines()), label="save confirmation")
        savedir = Path(store.resolve_savedir(store.get(pid)))
        self.assertTrue((savedir / "worlds_local" / "BenchWorld.db").is_file())
        self.assertTrue((savedir / "adminlist.txt").is_file())
        # graceful stop → save + exit
        self.mgr.stop(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")
        logfile = store.logs_dir(pid) / "console.log"
        self.assertTrue(logfile.is_file())
        text = logfile.read_text(encoding="utf-8")
        self.assertIn("> save", text)
        self.assertTrue(any("Stopping server" in x for x in self.lines(stream="sys")))
        self.assertFalse(self.mgr.start("missing-id"))

    def test_start_repairs_stale_managed_junction(self):
        p = self.new_server()
        pid = p["id"]
        sdir = Path(p["serverDir"])
        alias = sdir / "valheim_Data"
        alias.mkdir()
        stale = self.tmp / "stale-managed"
        stale.mkdir()
        (stale / "Stale.dll").write_text("stale", encoding="utf-8")
        link = alias / "Managed"
        res = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(stale)],
                             capture_output=True, text=True, errors="replace")
        self.assertEqual(res.returncode, 0, (res.stderr or res.stdout or "").strip())
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running after repair")
        target = sdir / "valheim_server_Data" / "Managed"
        self.assertFalse(os.path.isjunction(link))
        self.assertTrue(link.is_dir())
        self.assertTrue(os.path.samefile(link / "Assembly-CSharp.dll", target / "Assembly-CSharp.dll"))
        self.assertFalse((link / "Stale.dll").exists())
        self.assertTrue(any("Repaired the Online-Fix server layout" in x for x in self.lines(stream="sys")))
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")

    def test_start_retries_after_onlinefix_load_dialog(self):
        p = self.new_server()
        pid = p["id"]
        first_pid = []

        def fake_dialog(proc_pid):
            if not first_pid:
                first_pid.append(proc_pid)
                return r"Failed to load C:\srv\valheim_Data\Managed\com.rlabrecque.steamworks.net.dll"
            return ""

        with mock.patch.object(server, "_onlinefix_dialog_error", side_effect=fake_dialog), \
                mock.patch.object(server, "ONLINEFIX_DIALOG_POLL", 0.05), \
                mock.patch.object(server, "ONLINEFIX_RETRY_DELAY", 0.05):
            self.assertTrue(self.mgr.start(pid))
            self.wait(lambda: self.mgr.status(pid) == "running", label="running after retry")
        self.assertTrue(first_pid)
        self.assertTrue(any("Online-Fix reported: Failed to load" in x for x in self.lines(stream="sys")))
        self.assertTrue(any("Retrying server launch (1 of 2)" in x for x in self.lines(stream="sys")))
        launched = self.lines(stream="sys", contains="Launched valheim_server.exe")
        self.assertGreaterEqual(len(launched), 2)
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")

    def test_start_reports_persistent_onlinefix_load_dialog(self):
        p = self.new_server()
        pid = p["id"]
        msg = r"Failed to load D:\test\valheim_Data\Managed\com.rlabrecque.steamworks.net.dll"
        with mock.patch.object(server, "_onlinefix_dialog_error", return_value=msg), \
                mock.patch.object(server, "ONLINEFIX_DIALOG_POLL", 0.05), \
                mock.patch.object(server, "ONLINEFIX_RETRY_DELAY", 0.05):
            self.assertTrue(self.mgr.start(pid))
            self.wait(lambda: self.mgr.status(pid) == "crashed", label="crashed after retries")
        launched = self.lines(stream="sys", contains="Launched valheim_server.exe")
        self.assertEqual(len(launched), 1 + server.ONLINEFIX_RETRIES)
        self.assertTrue(any("Online-Fix could not load its managed files" in x for x in self.lines(stream="err")))
        toasts = [ev for ev in self.events if ev.get("type") == "toast" and ev.get("level") == "error"]
        self.assertTrue(any("Online-Fix could not load" in t.get("message", "") for t in toasts))

    def test_prestart_backup_and_log_rotation(self):
        p = self.new_server()
        pid = p["id"]
        savedir = Path(store.resolve_savedir(p))
        (savedir / "worlds_local").mkdir(parents=True)
        (savedir / "worlds_local" / "BenchWorld.db").write_text("old-world", encoding="utf-8")
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="first running")
        self.mgr.stop(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="first stopped")
        backups = store.list_backups(store.get(pid))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0]["reason"], "pre-start")
        # second start rotates the previous server.log
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="second running")
        self.mgr.stop(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="second stopped")
        logs = store.logs_dir(pid)
        rotated = [x.name for x in logs.iterdir() if x.name.startswith("server-") and x.name.endswith(".log")]
        self.assertEqual(len(rotated), 1, list(logs.iterdir()))
        self.assertEqual(len(store.list_backups(store.get(pid))), 2)
        # console output file kept the run
        console = (logs / "console.log").read_text(encoding="utf-8")
        self.assertIn("Valheim fake server starting", console)

    def test_restart_and_kill(self):
        p = self.new_server()
        pid = p["id"]
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running")
        first_pid = self.mgr.snapshot(pid)["pid"]
        self.assertTrue(self.mgr.restart(pid))
        self.wait(lambda: self.mgr.status(pid) == "running" and self.mgr.snapshot(pid)["pid"] not in (None, first_pid),
                  timeout=15, label="restarted running")
        second_pid = self.mgr.snapshot(pid)["pid"]
        self.assertNotEqual(first_pid, second_pid)
        self.assertTrue(any("Restarting server" in x for x in self.lines(stream="sys")))
        # restart while stopped just starts
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="killed stopped")
        self.assertTrue(self.mgr.restart(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running after restart-when-stopped")
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="final stop")

    def test_crash_auto_restart_limit(self):
        p = self.new_server(extra={"extraArgs": "-crash", "restartDelaySec": 1, "autoRestart": True})
        pid = p["id"]
        with mock.patch.object(server, "RESTART_MAX", 2):
            self.assertTrue(self.mgr.start(pid))
            self.wait(lambda: self.mgr.status(pid) == "crashed" and not self.mgr.snapshot(pid)["busy"],
                      timeout=20, label="auto-restart exhausted")
        msgs = self.lines(stream="sys")
        self.assertEqual(sum(1 for x in msgs if "Auto-restart in 1s" in x), 2, msgs)
        self.assertTrue(any("keeps crashing" in x for x in self.lines(stream="err")), self.lines(stream="err"))
        toast = [e for e in self.events if e.get("type") == "toast" and e.get("level") == "error"]
        self.assertTrue(toast)
        self.assertTrue(self.mgr.snapshot(pid)["exitCode"] == 3)

    def test_port_in_use_refused(self):
        import socket
        p = self.new_server()
        pid = p["id"]
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("0.0.0.0", p["port"]))
        try:
            self.assertFalse(self.mgr.start(pid))
        finally:
            s.close()
        self.assertEqual(self.mgr.status(pid), "stopped")
        toasts = [e for e in self.events if e.get("type") == "toast" and e.get("level") == "error"]
        self.assertTrue(any("already in use" in t["message"] for t in toasts), toasts)
        # free again → starts fine
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running after free")
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")

    def test_start_without_exe_refused(self):
        p = self.new_server(extra={"serverDir": str(self.tmp / "empty-srv")})
        res = self.mgr.start(p["id"])
        self.assertFalse(res)
        toasts = [e for e in self.events if e.get("type") == "toast" and e.get("level") == "error"]
        self.assertTrue(any("valheim_server.exe" in t["message"] for t in toasts), toasts)


class SetupTests(Bench):
    def make_fix_zip(self) -> Path:
        return make_zip(self.tmp / "OnlineFix-Valheim.zip", {
            "valheim_data/managed/Assembly-CSharp.dll": "patched-assembly",
            "valheim_data/plugins/BepInEx.dll": "bepinex-core",
            "steam_api64.dll": "fix-steam-api",
            "winhttp.dll": "doorstop-loader",
            "OnlineFix.ini": "fake ini",
        })

    def test_setup_installs_and_applies_fix(self):
        p = store.create("Setup")
        sdir = self.tmp / "install-here"
        fam = self.fixtures / "fake_steamcmd.exe"
        store.update(p["id"], {"serverDir": str(sdir), "steamcmdPath": str(fam), "port": 33001, "tunnelAuto": False})
        pid = p["id"]
        z = self.make_fix_zip()
        self.assertTrue(self.mgr.setup_from_zip(pid, str(z)))
        self.wait(lambda: self.mgr.status(pid) == "installed" or self.mgr.status(pid) == "stopped", timeout=20, label="setup done")
        self.wait(lambda: any(e.get("type") == "report" for e in self.events), timeout=5, label="report event")
        report_ev = [e for e in self.events if e.get("type") == "report"][0]
        self.assertTrue(report_ev["report"]["ok"])
        prof = store.get(pid)
        self.assertEqual(Path(prof["serverDir"]), sdir)
        self.assertTrue((sdir / "valheim_server.exe").is_file())
        self.assertTrue(prof["fixAppliedAt"] > 0)
        self.assertTrue(prof["fixZip"].endswith("OnlineFix-Valheim.zip"))
        self.assertEqual((sdir / "steam_appid.txt").read_text(encoding="utf-8"), "892970")
        self.assertEqual((sdir / "valheim_server_Data" / "Managed" / "Assembly-CSharp.dll").read_text(encoding="utf-8"), "patched-assembly")
        self.assertEqual((sdir / "valheim_server_Data" / "Managed" / "Assembly-CSharp.dll.orig").read_text(encoding="utf-8"), "original-managed")
        self.assertEqual((sdir / "valheim_server_Data" / "Plugins" / "BepInEx.dll").read_text(encoding="utf-8"), "bepinex-core")
        self.assertEqual((sdir / "steam_api64.dll").read_text(encoding="utf-8"), "fix-steam-api")
        self.assertFalse(os.path.isjunction(sdir / "valheim_Data" / "Managed"))
        self.assertTrue(os.path.samefile(sdir / "valheim_Data" / "Managed" / "Assembly-CSharp.dll",
                                         sdir / "valheim_server_Data" / "Managed" / "Assembly-CSharp.dll"))
        self.assertTrue(any("Update state" in x or "Installing Valheim" in x or "SteamCMD finished" in x for x in self.lines()))
        # setup toast
        toasts = [e for e in self.events if e.get("type") == "toast"]
        self.assertTrue(any(t.get("level") == "ok" and "Online-Fix ready" in t.get("message", "") for t in toasts), toasts)
        # second apply skips SteamCMD
        self.events.clear()
        self.assertTrue(self.mgr.setup_from_zip(pid, str(z)))
        self.wait(lambda: any(e.get("type") == "report" for e in self.events), timeout=20, label="second report")
        self.assertTrue(any("skipping SteamCMD" in x for x in self.lines()), self.lines())
        # now the server can start from the installed dir
        self.assertTrue(self.mgr.start(pid))
        self.wait(lambda: self.mgr.status(pid) == "running", label="running from installed dir")
        self.mgr.kill(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")

    def test_setup_precheck_rejects_junk(self):
        p = store.create("Junk")
        store.update(p["id"], {"serverDir": str(self.tmp / "junk-srv"), "steamcmdPath": str(self.fixtures / "fake_steamcmd.exe")})
        junk = make_zip(self.tmp / "holiday.zip", {"photos/cat.jpg": "meow", "notes.txt": "x"})
        self.events.clear()
        self.assertFalse(self.mgr.setup_from_zip(p["id"], str(junk)))
        self.assertEqual(self.mgr.status(p["id"]), "stopped")
        toasts = [e for e in self.events if e.get("type") == "toast" and e.get("level") == "error"]
        self.assertTrue(toasts and "Online-Fix" in toasts[0]["message"], toasts)
        self.assertFalse(self.mgr.setup_from_zip(p["id"], str(self.tmp / "nope.zip")))
        self.assertFalse((self.tmp / "junk-srv" / "valheim_server.exe").exists())

    def test_setup_cancel_during_install(self):
        p = store.create("Cancel")
        slow = self.tmp / "slow_steamcmd.exe"
        (self.tmp / "slow_steamcmd.cs").write_text(
            'using System; using System.Threading; class S { static int Main() { Console.WriteLine("starting"); '
            'Console.Out.Flush(); Thread.Sleep(30000); return 0; } }', encoding="utf-8")
        # compile the slow fake only if csc is available; otherwise skip
        csc = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
        if not Path(csc).is_file():
            self.skipTest("csc.exe not available")
        r = subprocess.run([csc, "/nologo", f"/out:{slow}", str(self.tmp / "slow_steamcmd.cs")], capture_output=True)
        if r.returncode != 0:
            self.skipTest("could not compile slow fake")
        store.update(p["id"], {"serverDir": str(self.tmp / "cancel-srv"), "steamcmdPath": str(slow)})
        pid = p["id"]
        z = self.make_fix_zip()
        self.assertTrue(self.mgr.setup_from_zip(pid, str(z)))
        # the first SteamCMD pass is now the self-update/bootstrap ("Preparing SteamCMD…")
        self.wait(lambda: any(e.get("type") == "state" and e.get("task")
                              and ("Preparing SteamCMD" in e["task"].get("label", "")
                                   or "Installing Valheim" in e["task"].get("label", ""))
                              for e in self.events), timeout=10, label="install step")
        self.mgr.cancel_task(pid)
        self.wait(lambda: self.mgr.status(pid) == "stopped" and not self.mgr.snapshot(pid)["busy"], timeout=15, label="cancelled")
        self.assertTrue(any("Setup cancelled" in x for x in self.lines(stream="sys")), self.lines())
        self.assertIsNone(store.get(pid)["fixAppliedAt"] or None)


class TunnelTests(Bench):
    def _activate_server(self, pid: str):
        self.wait(lambda: self.mgr.status(pid) == "running", label="running")

    def test_link_then_auto_tunnel_and_stop(self):
        p = self.new_server()
        pid = p["id"]
        store.update(pid, {"tunnelAuto": True})
        opened = []
        order = []
        with mock.patch.object(playit, "register_claim", lambda code: order.append("register") or "WaitingForUserVisit"), \
                mock.patch.object(playit, "claim_setup", lambda code: "UserAccepted"), \
                mock.patch.object(playit, "claim_exchange", lambda code: "secret-linked"), \
                mock.patch.object(self.mgr, "_open_url", lambda url: (order.append("open"), opened.append(url))):
            self.assertTrue(self.mgr.link_playit())
            self.wait(lambda: self.mgr.playit_state(pid)["linked"], timeout=8, label="linked")
        # the claim is registered with playit.gg BEFORE the browser opens, so
        # the claim page lands on the approve screen instead of "Agent is offline"
        self.assertEqual(order, ["register", "open"])
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("https://playit.gg/claim/"))
        self.assertEqual(playit.load_secret(), "secret-linked")
        self.assertFalse(self.mgr.link_playit())

        agent_calls = []
        spawned = []

        def fake_spawn(path, socket_name="valheim-bench-playitd"):
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            spawned.append(proc)
            agent_calls.append(path)
            return proc

        requested = {}

        def fake_ensure(secret, local_port, tunnel_type="valheim", name=None, should_cancel=None, timeout=90, interval=3.0):
            requested.update(secret=secret, port=local_port, type=tunnel_type, name=name)
            return {"id": "t1", "display_address": "bench.gl.at.ply.gg:45678"}

        with mock.patch.object(playit, "get_agent_path", lambda log=None, should_cancel=None: sys.executable), \
                mock.patch.object(playit, "spawn_agent", fake_spawn), \
                mock.patch.object(playit, "ensure_tunnel", fake_ensure):
            self.assertTrue(self.mgr.start(pid))
            self._activate_server(pid)
            self.wait(lambda: self.mgr.playit_state(pid)["status"] == "online", timeout=10, label="tunnel online")
            st = self.mgr.playit_state(pid)
            self.assertEqual(st["address"], "bench.gl.at.ply.gg:45678")
            self.assertEqual(store.get(pid)["tunnelAddress"], "bench.gl.at.ply.gg:45678")
            self.assertEqual(requested["secret"], "secret-linked")
            self.assertEqual(requested["port"], p["port"])
            self.assertEqual(requested["type"], "valheim")
            self.assertEqual(len(agent_calls), 1)
            self.assertIsNotNone(self.mgr._agent_proc)
            self.assertTrue(any("Public address is live" in x for x in self.lines(stream="playit")))
            # turn off tunnel → agent gets stopped
            self.mgr.stop_tunnel(pid)
            self.wait(lambda: self.mgr.playit_state(pid)["status"] == "off", label="tunnel off")
            self.wait(lambda: self.mgr._agent_proc is None, label="agent released")
            # turn on again → reuses the saved address
            self.assertTrue(self.mgr.start_tunnel(pid))
            self.wait(lambda: self.mgr.playit_state(pid)["status"] == "online", timeout=10, label="tunnel online again")
            # stopping the server stops the tunnel + agent
            self.mgr.kill(pid)
            self.wait(lambda: self.mgr.status(pid) == "stopped", timeout=10, label="stopped")
            self.wait(lambda: self.mgr.playit_state(pid)["status"] == "off", label="tunnel off on stop")
            self.wait(lambda: self.mgr._agent_proc is None, label="agent gone")
        for proc in spawned:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        # unlink
        self.mgr.unlink_playit()
        self.assertIsNone(playit.load_secret())
        self.assertFalse(self.mgr.playit_state(pid)["linked"])

    def test_link_cancel_and_failure(self):
        p = self.new_server()
        pid = p["id"]
        started = []

        def slow_wait(code, should_cancel=None, timeout=900, interval=2.0):
            started.append(code)
            while not (should_cancel and should_cancel()):
                time.sleep(0.02)
            raise playit.PlayitError("Cancelled")

        with mock.patch.object(playit, "register_claim", lambda code: "WaitingForUserVisit"), \
                mock.patch.object(playit, "claim_setup", lambda code: "WaitingForUserVisit"), \
                mock.patch.object(playit, "wait_for_claim", slow_wait), \
                mock.patch.object(self.mgr, "_open_url", lambda url: None):
            self.assertTrue(self.mgr.link_playit())
            self.wait(lambda: self.mgr.playit_state(pid)["linking"], timeout=3, label="linking state")
            self.wait(lambda: self.mgr.playit_state(pid)["claim_url"], timeout=3, label="claim url")
            self.mgr.cancel_link()
            self.wait(lambda: not self.mgr.playit_state(pid)["linking"], timeout=5, label="link cancelled")
        self.assertEqual(len(started), 1)
        self.assertIsNone(playit.load_secret())
        toasts = [e for e in self.events if e.get("type") == "toast"]
        self.assertTrue(any("cancelled" in t.get("message", "").lower() for t in toasts), toasts)
        with mock.patch.object(playit, "register_claim", lambda code: "WaitingForUserVisit"), \
                mock.patch.object(playit, "wait_for_claim", side_effect=playit.PlayitError("AgentOverLimit")), \
                mock.patch.object(self.mgr, "_open_url", lambda url: None):
            self.events.clear()
            self.assertTrue(self.mgr.link_playit())
            self.wait(lambda: any(e.get("type") == "toast" and e.get("level") == "error" for e in self.events),
                      timeout=5, label="link failure toast")
            self.wait(lambda: not self.mgr.playit_state(pid)["linking"], timeout=5, label="link failed")
        toasts = [e for e in self.events if e.get("type") == "toast"]
        self.assertTrue(any(t.get("level") == "error" and "tunnel limit" in t.get("message", "") for t in toasts), toasts)
        # registration errors surface without opening a dead claim page
        with mock.patch.object(playit, "register_claim", side_effect=playit.PlayitError("NetworkError")), \
                mock.patch.object(self.mgr, "_open_url", lambda url: self.fail("browser opened before claim registered")):
            self.events.clear()
            self.assertTrue(self.mgr.link_playit())
            self.wait(lambda: any(e.get("type") == "toast" and e.get("level") == "error" for e in self.events),
                      timeout=5, label="register failure toast")
            self.wait(lambda: not self.mgr.playit_state(pid)["linking"], timeout=5, label="link reset")
        toasts = [e for e in self.events if e.get("type") == "toast"]
        self.assertTrue(any("could not reach playit.gg" in t.get("message", "") for t in toasts), toasts)
        self.assertEqual(self.mgr._playit_error_text(playit.PlayitError("NotLinked")), "playit.gg is not linked yet.")

    def test_tunnel_error_and_agent_failure(self):
        p = self.new_server()
        pid = p["id"]
        store.update(pid, {"tunnelAuto": True})
        playit.save_secret("sec")
        with mock.patch.object(playit, "get_agent_path", lambda log=None, should_cancel=None: sys.executable), \
                mock.patch.object(playit, "spawn_agent", lambda path, socket_name="x": subprocess.Popen(
                    [sys.executable, "-c", "import sys; sys.exit(7)"])), \
                mock.patch.object(self.mgr, "_open_url", lambda url: None):
            self.assertTrue(self.mgr.start(pid))
            self.wait(lambda: self.mgr.status(pid) == "running", label="running")
            self.wait(lambda: self.mgr.playit_state(pid)["status"] == "error", timeout=10, label="tunnel error")
            self.wait(lambda: any("playit.gg:" in t.get("message", "") for t in self.events if t.get("type") == "toast"),
                      timeout=3, label="agent error toast")
            st = self.mgr.playit_state(pid)
            self.assertIn("agent", st["error"].lower())
            self.mgr.kill(pid)
            self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")

    def test_invalid_saved_link_is_dropped_for_relink(self):
        p = self.new_server()
        pid = p["id"]
        store.update(pid, {"tunnelAuto": True})
        playit.save_secret("stale-secret")
        with mock.patch.object(playit, "get_agent_path", lambda log=None, should_cancel=None: sys.executable), \
                mock.patch.object(playit, "spawn_agent", lambda path, socket_name="x": subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"])), \
                mock.patch.object(playit, "ensure_tunnel", side_effect=playit.PlayitError("InvalidAgentKey")), \
                mock.patch.object(self.mgr, "_open_url", lambda url: None):
            self.assertTrue(self.mgr.start(pid))
            self.wait(lambda: self.mgr.status(pid) == "running", label="running")
            self.wait(lambda: not self.mgr.playit_state(pid)["linked"], timeout=10, label="stale link dropped")
            self.wait(lambda: any("no longer valid" in t.get("message", "")
                                  for t in self.events if t.get("type") == "toast"),
                      timeout=5, label="relink toast")
            self.assertIsNone(playit.load_secret())
            self.assertEqual(self.mgr.playit_state(pid)["status"], "off")
            self.mgr.kill(pid)
            self.wait(lambda: self.mgr.status(pid) == "stopped", label="stopped")


class UITests(Bench):
    def setUp(self):
        super().setUp()
        os.environ["VALHEIMBENCH_SKIP_STEAM"] = "1"
        from vb import ui
        self.ui = ui
        self.app = ui.App()
        self.app.withdraw()
        self.app.update_idletasks()

    def tearDown(self):
        try:
            self.app.mgr.shutdown()
        except Exception:
            pass
        try:
            self.app.destroy()
        except Exception:
            pass
        os.environ.pop("VALHEIMBENCH_SKIP_STEAM", None)
        super().tearDown()

    def ui_profile(self, pid=None) -> dict:
        p = store.get(pid) if pid else None
        if p is None:
            self.app._new_profile()
            pid = self.app.profiles[0]["id"]
            p = store.get(pid)
        else:
            self.app.current_id = pid
            self.app._loaded_pid = None
            self.app._load_profiles(select_first=True)
        sdir = self.tmp / "ui-srv"
        if not (sdir / "valheim_server.exe").is_file():
            (sdir / "valheim_server_Data" / "Managed").mkdir(parents=True, exist_ok=True)
            (sdir / "valheim_server_Data" / "Plugins").mkdir(parents=True, exist_ok=True)
            (sdir / "valheim_server.exe").write_bytes((self.fixtures / "fake_server.exe").read_bytes())
        store.update(pid, {"serverDir": str(sdir), "port": 32300})
        self.app._reload_profiles()
        self.app.update_idletasks()
        return store.get(pid)

    def test_empty_state_new_settings_delete(self):
        app = self.app
        self.assertEqual(app.profiles, [])
        self.assertIsNone(app.current_id)
        app._new_profile()
        self.assertEqual(len(app.profiles), 1)
        self.assertEqual(app._tab_name, "settings")
        pid = app.profiles[0]["id"]
        self.assertEqual(app._loaded_pid, pid)
        # save invalid world name → error, nothing stored
        app.set_vars["worldName"].set("bad world")
        app._save_settings()
        self.assertIn("World name", app.lbl_set_status.cget("text"))
        self.assertEqual(store.get(pid)["worldName"], "Dedicated")
        # invalid port text
        app.set_vars["port"].set("abc")
        app._save_settings()
        self.assertIn("Port must be a number", app.lbl_set_status.cget("text"))
        # invalid password
        app.set_vars["port"].set("24600")
        app.set_vars["worldName"].set("Dedicated")
        app.set_vars["password"].set("ab")
        app._save_settings()
        self.assertIn("Password", app.lbl_set_status.cget("text"))
        # valid save
        app.set_vars["serverName"].set("Bench Server")
        app.set_vars["worldName"].set("BenchWorld_1")
        app.set_vars["password"].set("secret123")
        app.set_vars["extraArgs"].set("-preset hard")
        app.set_bools["isPublic"].set(False)
        app.set_bools["crossplay"].set(False)
        app.set_bools["tunnelAuto"].set(True)
        app.env_text.delete("1.0", tk_end())
        app.env_text.insert("1.0", "DOORSTOP_ENABLE=TRUE")
        app._save_settings()
        self.assertIn("Saved", app.lbl_set_status.cget("text"))
        got = store.get(pid)
        self.assertEqual((got["serverName"], got["worldName"], got["password"], got["port"]), ("Bench Server", "BenchWorld_1", "secret123", 24600))
        self.assertEqual(got["extraArgs"], "-preset hard")
        self.assertEqual(got["env"], "DOORSTOP_ENABLE=TRUE")
        self.assertEqual(app.profiles[0]["worldName"], "BenchWorld_1")
        # revert restores saved values
        app.set_vars["worldName"].set("ChangedButNotSaved")
        app._revert_settings()
        self.assertEqual(app.set_vars["worldName"].get(), "BenchWorld_1")
        # second profile + cancel delete dialog keeps it
        app._new_profile()
        self.assertEqual(len(app.profiles), 2)
        second = app.current_id
        self.assertEqual(app._screen, "detail")
        self.assertEqual(app._tab_name, "settings")
        with mock.patch.object(app, "_ask_delete_profile", return_value=None):
            self.assertFalse(app._delete_profile(second))
        self.assertEqual(len(app.profiles), 2)
        with mock.patch.object(app, "_ask_delete_profile", return_value="profile"):
            self.assertTrue(app._delete_profile(second))
        self.assertEqual(len(app.profiles), 1)
        self.assertEqual(app._screen, "library")
        # delete the remaining profiles → empty state
        app._new_profile()
        self.assertEqual(len(app.profiles), 2)
        with mock.patch.object(app, "_ask_delete_profile", return_value="profile"):
            for _ in range(3):
                if not app.profiles:
                    break
                if app._loaded_pid not in [x["id"] for x in app.profiles]:
                    app.current_id = app.profiles[0]["id"]
                    app._loaded_pid = None
                    app._load_profiles(select_first=True)
                app._delete_profile()
        self.assertEqual(app.profiles, [])
        self.assertIsNone(app.current_id)
        self.assertEqual(app._screen, "library")
        self.assertTrue(hasattr(app, "btn_empty_new"))

    def test_settings_autosave_before_leaving_tab_or_starting(self):
        app = self.app
        p = self.ui_profile()
        pid = p["id"]
        custom = self.tmp / "custom-server"
        custom.mkdir()
        app._show_tab("settings")
        app.set_vars["serverDir"].set(str(custom))
        app.set_vars["port"].set("32400")
        self.assertTrue(app._settings_dirty())
        app._show_tab("dashboard")
        self.assertEqual(app._tab_name, "dashboard")
        saved = store.get(pid)
        self.assertEqual(saved["serverDir"], str(custom))
        self.assertEqual(saved["port"], 32400)
        self.assertFalse(app._settings_dirty())
        # invalid pending edits block leaving Settings, starting and setup
        app._show_tab("settings")
        app.set_vars["port"].set("not-a-port")
        app._show_tab("dashboard")
        self.assertEqual(app._tab_name, "settings")
        self.assertIn("Port must be a number", app.lbl_set_status.cget("text"))
        with mock.patch.object(app.mgr, "start") as start:
            app._act_start()
            start.assert_not_called()
        self.assertEqual(store.get(pid)["port"], 32400)
        with mock.patch.object(self.ui.filedialog, "askopenfilename") as ask, \
                mock.patch.object(app.mgr, "setup_from_zip") as setup:
            app._choose_zip()
            ask.assert_not_called()
            setup.assert_not_called()
        # fixing the field lets start through with the new port and folder
        app.set_vars["port"].set("32401")
        with mock.patch.object(app.mgr, "start") as start:
            app._act_start()
            start.assert_called_once_with(pid)
        self.assertEqual(store.get(pid)["port"], 32401)
        self.assertEqual(store.get(pid)["serverDir"], str(custom))

    def test_public_card_states_and_copy(self):
        app = self.app
        p = self.ui_profile()
        pid = p["id"]
        app._refresh_public_card()
        self.assertEqual(app.pub_chip.cget("text"), "NOT LINKED")
        self.assertEqual(app.pub_addr.cget("text"), "Not created yet")
        self.assertFalse(app.btn_pub_copy._enabled)
        btn_texts = [w.cget("text") for w in app.pub_controls.winfo_children() if w.winfo_class() == "Button"]
        self.assertIn("Link playit.gg", btn_texts)
        base = {"linked": True, "linking": False, "claim_url": None, "status": "off", "address": "",
                "error": "", "auto": True, "serverActive": False, "serverStatus": "stopped"}
        # linking state
        linking = {**base, "linked": False, "linking": True, "claim_url": "https://playit.gg/claim/abc123"}
        with mock.patch.object(app.mgr, "playit_state", return_value=linking):
            app._refresh_public_card()
            self.assertEqual(app.pub_chip.cget("text"), "LINKING…")
            self.assertIn("Approve", app.pub_sub.cget("text"))
            texts = [w.cget("text") for w in app.pub_controls.winfo_children()]
            self.assertIn("https://playit.gg/claim/abc123", texts)
            self.assertIn("Cancel", texts)
            app.cmd_history = []
        # linked + online
        online = {**base, "status": "online", "address": "bench.gl.at.ply.gg:45678", "serverActive": True}
        with mock.patch.object(app.mgr, "playit_state", return_value=online):
            app._refresh_public_card()
            self.assertEqual(app.pub_chip.cget("text"), "ONLINE")
            self.assertEqual(app.pub_addr.cget("text"), "bench.gl.at.ply.gg:45678")
            self.assertTrue(app.btn_pub_copy._enabled)
            self.assertIn("UDP 32300", app.pub_sub.cget("text"))
            self.assertEqual(app.d_values["public"], "bench.gl.at.ply.gg:45678")
            self.assertEqual(app.d_rows["public"][0].cget("text"), "bench.gl.at.ply.gg:45678")
            self.assertEqual(app.d_values["local"], "127.0.0.1:32300")
            self.assertIn(":32300", app.d_values["lan"])
            app._copy_pub()
            self.assertEqual(app.clipboard_get(), "bench.gl.at.ply.gg:45678")
            # toggle off calls stop_tunnel
            with mock.patch.object(app.mgr, "stop_tunnel") as st, mock.patch.object(app.mgr, "start_tunnel") as stt:
                app._toggle_tunnel()
                st.assert_called_once_with(pid)
                stt.assert_not_called()
            # unchecking "start with the server" saves the flag
            self.assertFalse(app.var_tunnel_auto.get() is None)
            app.var_tunnel_auto.set(False)
            app._save_tunnel_auto()
            self.assertFalse(store.get(pid)["tunnelAuto"])
            store.update(pid, {"tunnelAuto": True})
            app._reload_profiles()
        # error state
        err = {**base, "status": "error", "address": "bench.gl.at.ply.gg:45678", "error": "network down", "serverActive": True}
        with mock.patch.object(app.mgr, "playit_state", return_value=err):
            app._refresh_public_card()
            self.assertEqual(app.pub_chip.cget("text"), "ERROR")
            self.assertIn("Tunnel problem", app.pub_sub.cget("text"))
            texts = [w.cget("text") for w in app.pub_controls.winfo_children() if w.winfo_class() == "Button"]
            self.assertIn("Retry tunnel", texts)
            with mock.patch.object(app.mgr, "stop_tunnel") as st, mock.patch.object(app.mgr, "start_tunnel") as stt:
                app._toggle_tunnel()
                stt.assert_called_once_with(pid)
                st.assert_not_called()
        # ready but off
        ready = {**base, "serverActive": True, "serverStatus": "running"}
        with mock.patch.object(app.mgr, "playit_state", return_value=ready):
            app._refresh_public_card()
            self.assertEqual(app.pub_chip.cget("text"), "READY")
            self.assertIn("not shared yet", app.pub_sub.cget("text"))
        # offline, no server running
        off = {**base, "serverActive": False, "status": "off"}
        with mock.patch.object(app.mgr, "playit_state", return_value=off):
            app._refresh_public_card()
            self.assertEqual(app.pub_chip.cget("text"), "OFFLINE")
            self.assertIn("Start the server", app.pub_sub.cget("text"))
        app._refresh_public_card()
        self.assertEqual(app.pub_chip.cget("text"), "NOT LINKED")
        self.assertEqual(app.mgr.require_steam, False)

    def test_console_steps_backups_and_events(self):
        from tkinter import END as tk_end
        app = self.app
        p = self.ui_profile()
        pid = p["id"]
        # console
        app._show_tab("console")
        self.assertEqual(app._tab_name, "console")
        app._handle_event({"type": "log", "profileId": pid, "stream": "out", "line": "hello console line", "ts": 1700000000.0})
        app._handle_event({"type": "log", "profileId": "other", "stream": "out", "line": "ignored line", "ts": 1700000000.0})
        text = app.console_text.get("1.0", "end")
        self.assertIn("hello console line", text)
        self.assertNotIn("ignored line", text)
        app.cmd_entry.insert(0, "save")
        app._send_command()
        self.assertEqual(app.cmd_history, [])
        app._clear_console_view()
        self.assertEqual(app.console_text.get("1.0", "end").strip(), "")
        # steps
        app._show_tab("dashboard")
        app._refresh_steps()
        self.assertEqual(app.step1_state.cget("text"), "Installed")
        self.assertEqual(app.step2_state.cget("text"), "Not applied yet")
        self.assertEqual(app.step3_state.cget("text"), "Stopped")
        self.assertIn("32300", app.step3_detail.cget("text"))
        self.assertEqual(app.btn_zip.cget("text"), "Choose Online-Fix .zip…")
        store.update(pid, {"fixAppliedAt": 1700000000000, "fixReport": ["source: x.zip", "Done in 0.2s — 4 files copied"]})
        app._reload_profiles()
        self.assertEqual(app.step2_state.cget("text"), "Applied")
        self.assertEqual(app.btn_zip.cget("text"), "Re-apply .zip…")
        self.assertIn("Done in 0.2s", app.step2_detail.cget("text"))
        # report + toast + profiles events
        app._handle_event({"type": "report", "profileId": pid, "report": {"ok": True, "summary": "s"}})
        self.assertTrue(app.reports[pid]["ok"])
        app._handle_event({"type": "toast", "level": "ok", "message": "Toast works"})
        self.assertEqual(app.toast.cget("text"), "Toast works")
        store.create("Second")
        app._handle_event({"type": "profiles"})
        self.assertEqual(len(app.profiles), 2)
        app._sidebar_dot(pid, "running")
        # backups
        savedir = Path(store.resolve_savedir(store.get(pid)))
        (savedir / "worlds_local").mkdir(parents=True)
        (savedir / "worlds_local" / "BenchWorld_1.db").write_text("world-v1", encoding="utf-8")
        meta = store.create_backup(store.get(pid), "manual")
        app._show_tab("backups")
        self.assertEqual(app._tab_name, "backups")
        kids = app.bk_tree.get_children()
        self.assertEqual(len(kids), 1)
        self.assertEqual(app.bk_tree.item(kids[0], "values")[1], "manual")
        app.bk_tree.selection_set(kids[0])
        app._backup_sel_changed()
        self.assertTrue(app.btn_bk_restore._enabled)
        self.assertTrue(app.btn_bk_delete._enabled)
        (savedir / "worlds_local" / "BenchWorld_1.db").write_text("world-v2", encoding="utf-8")
        with mock.patch.object(self.ui.messagebox, "askyesno", return_value=True):
            app._backup_restore()
        self.assertEqual((savedir / "worlds_local" / "BenchWorld_1.db").read_text(encoding="utf-8"), "world-v1")
        kids = app.bk_tree.get_children()
        self.assertEqual(len(kids), 2)
        self.assertEqual(sorted(app.bk_tree.item(k, "values")[1] for k in kids), ["manual", "pre-restore"])
        app.bk_tree.selection_set(kids[0])
        with mock.patch.object(self.ui.messagebox, "askyesno", return_value=True):
            app._backup_delete()
        self.assertEqual(len(app.bk_tree.get_children()), 1)
        self.assertTrue(meta["name"])
        # restore refused while server is busy (mock snapshot)
        with mock.patch.object(app.mgr, "snapshot", return_value={"status": "running", "pid": 1, "startedAt": time.time(), "exitCode": None, "task": None, "busy": True}):
            app._backup_restore()
            app._show_tab("console")
            app._show_tab("dashboard")
            app._refresh_header()
            self.assertEqual(app.lbl_pill.cget("text"), "●  Online")
            self.assertIn("PID 1", app.lbl_pid.cget("text"))
        app._refresh_header()
        self.assertEqual(app.lbl_pill.cget("text"), "●  Offline")


    def test_start_script_tab(self):
        from tkinter import END
        end = END
        app = self.app
        p = self.ui_profile()
        pid = p["id"]
        script = server.start_script_path(p)
        stock = b'@echo off\r\nREM stock\r\nvalheim_server -name "My server" -password "secret" -crossplay\r\n'
        script.write_bytes(stock)
        app._show_tab("script")
        self.assertEqual(app._tab_name, "script")
        self.assertIn("script", app.tab_btns)
        self.assertEqual(app.lbl_script_path.cget("text"), str(script))
        self.assertEqual(app.script_text.get("1.0", "end-1c"), server.read_start_script(p))
        self.assertIn("Loaded 3 lines", app.lbl_script_status.cget("text"))
        # editing marks the editor dirty and refresh keeps the unsaved text
        app.script_text.delete("1.0", end)
        app.script_text.insert("1.0", "@echo off\nREM edited\nvalheim_server -name Edited\n")
        app._on_script_modified()
        self.assertTrue(app._script_dirty)
        self.assertIn("Unsaved", app.lbl_script_status.cget("text"))
        app._refresh_script()
        self.assertIn("REM edited", app.script_text.get("1.0", "end-1c"))
        # Ctrl+S / save writes CRLF and keeps the previous file as .bak
        self.assertEqual(app._on_ctrl_s(), "break")
        self.assertFalse(app._script_dirty)
        self.assertEqual(script.read_bytes(), b"@echo off\r\nREM edited\r\nvalheim_server -name Edited\r\n")
        self.assertEqual(script.with_name(script.name + ".bak").read_bytes(), stock)
        self.assertIn("Saved", app.lbl_script_status.cget("text"))
        self.assertIn(".bak", app.lbl_script_status.cget("text"))
        self.assertEqual(app.toast.cget("text"), "Start script saved.")
        # empty script is refused and leaves the file untouched
        app.script_text.delete("1.0", end)
        app._save_script()
        self.assertIn("empty", app.lbl_script_status.cget("text"))
        self.assertEqual(script.read_bytes(), b"@echo off\r\nREM edited\r\nvalheim_server -name Edited\r\n")
        # reload from disk discards local edits
        app.script_text.insert("1.0", "unsaved junk\n")
        app._on_script_modified()
        self.assertTrue(app._script_dirty)
        app._reload_script()
        self.assertFalse(app._script_dirty)
        self.assertNotIn("unsaved junk", app.script_text.get("1.0", "end-1c"))
        self.assertIn("Reloaded", app.lbl_script_status.cget("text"))
        # external change is picked up when returning to the tab
        script.write_bytes(b"@echo off\r\nREM external\r\n")
        app._show_tab("dashboard")
        app._show_tab("script")
        self.assertIn("REM external", app.script_text.get("1.0", "end-1c"))
        # sync rebuilds from the saved profile settings
        store.update(pid, {
            "serverName": "Bench Sync", "worldName": "SyncWorld_2", "password": "syncpass1",
            "port": 32345, "isPublic": True, "crossplay": True, "extraArgs": "-preset hard",
        })
        app._reload_profiles()
        app._sync_script()
        text = script.read_text(encoding="utf-8")
        self.assertIn('-name "Bench Sync"', text)
        self.assertIn("-port 32345", text)
        self.assertIn('-world "SyncWorld_2"', text)
        self.assertIn('-password "syncpass1"', text)
        self.assertIn("-public 1", text)
        self.assertIn("-crossplay", text)
        self.assertIn("-preset hard", text)
        self.assertIn("Sync", app.lbl_script_status.cget("text"))
        self.assertEqual(app.script_text.get("1.0", "end-1c"), server.read_start_script(store.get(pid)))
        self.assertIn(str(Path(store.resolve_savedir(store.get(pid)))), text)
        # missing script message + sync recreates it
        script.unlink()
        app._reload_script()
        self.assertEqual(app.script_text.get("1.0", "end-1c"), "")
        self.assertIn("not found", app.lbl_script_status.cget("text"))
        app._sync_script()
        self.assertTrue(script.is_file())
        self.assertIn('-name "Bench Sync"', script.read_text(encoding="utf-8"))
        # Ctrl+S is ignored outside the script tab
        app._show_tab("dashboard")
        self.assertIsNone(app._on_ctrl_s())

    def test_quick_filters(self):
        app = self.app
        p1 = self.ui_profile()
        p2 = store.create("Second")
        store.update(p2["id"], {"serverDir": p1["serverDir"], "port": 32310, "worldName": "WeekendWorld"})
        statuses = {p1["id"]: "running", p2["id"]: "stopped"}
        with mock.patch.object(app.mgr, "status", side_effect=lambda pid: statuses.get(pid, "stopped")):
            app._reload_profiles()
            app._show_library()
            self.assertEqual(app._screen, "library")
            self.assertEqual(app._filter, "all")
            self.assertEqual(set(app.filter_rows), {"all", "online", "offline"})
            self.assertEqual(set(app.view_rows), {"grid", "detailed"})
            self.assertEqual(app.lbl_stat_total.cget("text"), "2")
            self.assertEqual(app.lbl_stat_active.cget("text"), "1")
            self.assertEqual(app.lbl_lib_sub.cget("text"), "2 total servers")
            self.assertEqual(app._list_ids, [p1["id"], p2["id"]])
            self.assertEqual(app.card_rows[p1["id"]]["pill"].cget("text"), "●  Online")
            self.assertIsNone(app.card_rows[p2["id"]]["pill"])
            self.assertIsNone(app.card_rows[p1["id"]]["boot"])
            self.assertIsNotNone(app.card_rows[p2["id"]]["boot"])
            self.assertIn("UDP 32300", app.card_rows[p1["id"]]["sub"].cget("text"))
            self.assertEqual(app.card_rows[p1["id"]]["kind"], "card")
            self.assertEqual(app.filter_rows["all"][0].cget("bg"), self.ui.NAV_ACTIVE_BG)
            self.assertEqual(app.filter_rows["all"][2].cget("fg"), "#ffffff")
            self.assertEqual(app.filter_rows["online"][2].cget("fg"), self.ui.ZINC_400)
            app._set_filter("online")
            self.assertEqual(app._list_ids, [p1["id"]])
            self.assertEqual(app.filter_rows["online"][0].cget("bg"), self.ui.NAV_ACTIVE_BG)
            self.assertEqual(app.filter_rows["online"][2].cget("fg"), "#ffffff")
            self.assertEqual(app.filter_rows["all"][2].cget("fg"), self.ui.ZINC_400)
            app._set_filter("offline")
            self.assertEqual(app._list_ids, [p2["id"]])
            self.assertIsNone(app.card_rows[p2["id"]]["pill"])
            self.assertIsNotNone(app.card_rows[p2["id"]]["boot"])
            # view toggle: detailed rows include pill + trash + Boot text button
            app._set_view("detailed")
            self.assertEqual(app.view_rows["detailed"][0].cget("bg"), self.ui.NAV_ACTIVE_BG)
            self.assertEqual(app.card_rows[p2["id"]]["kind"], "row")
            self.assertEqual(app.card_rows[p2["id"]]["pill"].cget("text"), "●  Offline")
            self.assertEqual(app.card_rows[p2["id"]]["boot"].get_text(), "Boot")
            self.assertIsNotNone(app.card_rows[p2["id"]]["trash"])
            # a state event updates stats and re-applies the active filter
            statuses[p2["id"]] = "running"
            app._handle_event({"type": "state", "profileId": p2["id"], "status": "running"})
            self.assertEqual(app._list_ids, [])
            self.assertEqual(app.lbl_no_matches.cget("text"), "NO MATCHES FOUND")
            self.assertEqual(app.lbl_stat_active.cget("text"), "2")
            app._set_filter("all")
            self.assertEqual(set(app._list_ids), {p1["id"], p2["id"]})
            self.assertEqual(app.card_rows[p2["id"]]["pill"].cget("text"), "●  Online")
            self.assertIsNone(app.card_rows[p2["id"]]["boot"])
            app._set_view("grid")
            self.assertEqual(app.card_rows[p2["id"]]["kind"], "card")
            self.assertEqual(app.view_rows["grid"][0].cget("bg"), self.ui.NAV_ACTIVE_BG)

    def test_library_search_open_boot_and_new(self):
        app = self.app
        app._refresh_library_cards()
        self.assertEqual(app.lbl_stat_total.cget("text"), "0")
        self.assertEqual(app.lbl_stat_active.cget("text"), "0")
        self.assertEqual(app.lbl_lib_sub.cget("text"), "0 total servers")
        self.assertTrue(hasattr(app, "btn_empty_new"))
        self.assertEqual(app.btn_empty_new.get_text(), "NEW SERVER")
        app._open_library_settings()
        self.assertEqual(app._screen, "library")
        self.assertIn("Create a server first", app.toast.cget("text"))
        p1 = self.ui_profile()
        p2 = store.create("Weekend Crew")
        store.update(p2["id"], {"serverDir": p1["serverDir"], "port": 32310, "serverName": "Bench Server 2",
                                "worldName": "WeekendWorld"})
        app._reload_profiles()
        app._show_library()
        # search by name / serverName / worldName / port (case-insensitive)
        app.search_var.set("weekend")
        app.update_idletasks()
        self.assertEqual(app._list_ids, [p2["id"]])
        self.assertEqual(app.lbl_search_results.cget("text"), "Search Results  1")
        self.assertEqual(app.search_clear.winfo_manager(), "place")
        self.assertEqual(app.search_placeholder.winfo_manager(), "")
        app.search_var.set("BENCH SERVER 2")
        self.assertEqual(app._list_ids, [p2["id"]])
        app.search_var.set("32310")
        self.assertEqual(app._list_ids, [p2["id"]])
        app.search_var.set("dedicated")
        self.assertEqual(app._list_ids, [p1["id"]])
        app.search_var.set("zzz-nope")
        self.assertEqual(app._list_ids, [])
        self.assertEqual(app.lbl_search_results.cget("text"), "Search Results  0")
        self.assertEqual(app.lbl_no_matches.cget("text"), "NO MATCHES FOUND")
        app._clear_search()
        self.assertEqual(app._search, "")
        self.assertEqual(app.search_var.get(), "")
        self.assertEqual(set(app._list_ids), {p1["id"], p2["id"]})
        self.assertEqual(app.search_clear.winfo_manager(), "")
        self.assertEqual(app.search_placeholder.winfo_manager(), "place")
        # click card / labels -> dashboard for that profile
        app._open_server(p1["id"])
        self.assertEqual(app._screen, "detail")
        self.assertEqual(app._tab_name, "dashboard")
        self.assertEqual(app._loaded_pid, p1["id"])
        self.assertEqual(app.current_id, p1["id"])
        self.assertEqual(app.lbl_tab_title.cget("text"), "Dashboard")
        self.assertIn("UDP 32300", app.lbl_pid.cget("text"))
        app.btn_back.invoke()
        self.assertEqual(app._screen, "library")
        # boot from card stays in the library
        with mock.patch.object(app.mgr, "start", return_value=True) as start:
            app.card_rows[p2["id"]]["boot"].invoke()
            start.assert_called_once_with(p2["id"])
        self.assertEqual(app._screen, "library")
        app.update_idletasks()
        # footer Settings opens the current/first profile's Settings tab
        app._open_library_settings()
        self.assertEqual(app._screen, "detail")
        self.assertEqual(app._tab_name, "settings")
        self.assertIn(app._loaded_pid, {p1["id"], p2["id"]})
        app._show_library()
        # new profile from library clears search/filter, opens Settings
        app._set_filter("online")
        app.search_var.set("weekend")
        app._new_profile()
        self.assertEqual(len(app.profiles), 3)
        self.assertEqual(app._filter, "all")
        self.assertEqual(app._search, "")
        self.assertEqual(app.search_var.get(), "")
        self.assertEqual(app._screen, "detail")
        self.assertEqual(app._tab_name, "settings")
        self.assertEqual(app._loaded_pid, app.current_id)

    def test_delete_modes_files_shared_and_rename(self):
        app = self.app
        root = self.tmp / "delprofile"
        sdir = root / "server"
        savedir = root / "saved"
        sdir.mkdir(parents=True)
        savedir.mkdir(parents=True)
        (sdir / "valheim_server.exe").write_bytes(b"x")
        (savedir / "world.db").write_text("w", encoding="utf-8")
        p = store.create("Disposable")
        pid = p["id"]
        store.update(pid, {"serverDir": str(sdir), "savedir": str(savedir),
                           "worldName": "DisposeWorld", "port": 32400})
        inst = store.instance_dir(pid)
        (inst / "logs").mkdir(parents=True)
        (inst / "logs" / "console.log").write_text("x", encoding="utf-8")
        bk = store.backup_root(pid)
        bk.mkdir(parents=True)
        (bk / "b.txt").write_text("b", encoding="utf-8")
        app._reload_profiles()
        app._show_library()
        with mock.patch.object(app, "_ask_delete_profile", return_value=None) as ask:
            self.assertFalse(app._delete_profile(pid))
            ask.assert_called_once()
        self.assertIsNotNone(store.get(pid))
        self.assertTrue(sdir.exists())
        self.assertTrue(savedir.exists())
        # rename: cancel keeps, accept updates store + card title
        with mock.patch.object(self.ui.simpledialog, "askstring", return_value=None):
            app._rename_profile(pid)
        self.assertEqual(store.get(pid)["name"], "Disposable")
        with mock.patch.object(self.ui.simpledialog, "askstring", return_value="Renamed Spud"):
            app._rename_profile(pid)
        self.assertEqual(store.get(pid)["name"], "Renamed Spud")
        app.update_idletasks()
        self.assertEqual(app.card_rows[pid]["title"].cget("text"), "Renamed Spud")
        # delete profile only keeps every file on disk
        with mock.patch.object(app, "_ask_delete_profile", return_value="profile"):
            self.assertTrue(app._delete_profile(pid))
        self.assertIsNone(store.get(pid))
        self.assertTrue(sdir.exists())
        self.assertTrue(savedir.exists())
        self.assertTrue(inst.exists())
        self.assertTrue(bk.exists())
        # files mode removes custom serverDir, savedir, instance dir and backups
        p2 = store.create("Files Mode")
        pid2 = p2["id"]
        sdir2 = root / "srv2"
        saved2 = root / "saved2"
        sdir2.mkdir()
        saved2.mkdir()
        (sdir2 / "valheim_server.exe").write_bytes(b"x")
        (saved2 / "w.db").write_text("w", encoding="utf-8")
        inst2 = store.instance_dir(pid2)
        (inst2 / "logs").mkdir(parents=True)
        bk2 = store.backup_root(pid2)
        bk2.mkdir(parents=True)
        store.update(pid2, {"serverDir": str(sdir2), "savedir": str(saved2)})
        app._reload_profiles()
        with mock.patch.object(app, "_ask_delete_profile", return_value="files"):
            self.assertTrue(app._delete_profile(pid2))
        self.assertIsNone(store.get(pid2))
        self.assertFalse(sdir2.exists())
        self.assertFalse(saved2.exists())
        self.assertFalse(inst2.exists())
        self.assertFalse(bk2.exists())
        # default server dir (and folders nested inside it) are never deleted
        default_dir = self.tmp / "default-server"
        default_dir.mkdir()
        (default_dir / "keep.txt").write_text("keep", encoding="utf-8")
        with mock.patch.object(self.ui.store, "DEFAULT_SERVER_DIR", default_dir):
            pa = store.create("Default Dir")
            store.update(pa["id"], {"serverDir": str(default_dir)})
            app._reload_profiles()
            self.assertTrue(app._delete_profile(pa["id"], "files"))
            self.assertTrue((default_dir / "keep.txt").is_file())
            nested = default_dir / "nested"
            nested.mkdir()
            (nested / "keep.txt").write_text("keep", encoding="utf-8")
            pb = store.create("Nested Dir")
            store.update(pb["id"], {"serverDir": str(nested)})
            app._reload_profiles()
            self.assertTrue(app._delete_profile(pb["id"], "files"))
            self.assertTrue((nested / "keep.txt").is_file())
            # a serverDir shared with another profile is kept until the last one goes
            shared = self.tmp / "shared-server"
            shared.mkdir()
            (shared / "keep.txt").write_text("keep", encoding="utf-8")
            pc = store.create("Shared A")
            pd = store.create("Shared B")
            store.update(pc["id"], {"serverDir": str(shared)})
            store.update(pd["id"], {"serverDir": str(shared)})
            app._reload_profiles()
            self.assertTrue(app._delete_profile(pc["id"], "files"))
            self.assertTrue((shared / "keep.txt").is_file())
            self.assertTrue(app._delete_profile(pd["id"], "files"))
            self.assertFalse(shared.exists())
        # request flow uses the custom modal's answer
        pe = store.create("Modal Pick")
        app._reload_profiles()
        with mock.patch.object(app, "_ask_delete_profile", return_value="profile") as ask:
            app._request_delete_profile(pe["id"])
            ask.assert_called_once()
        self.assertIsNone(store.get(pe["id"]))


def tk_end():
    from tkinter import END
    return END


if __name__ == "__main__":
    unittest.main(verbosity=2)
