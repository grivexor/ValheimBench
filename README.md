# ValheimBench

**A native Windows desktop app that automates hosting a Valheim dedicated server for Online-Fix players.**

ValheimBench turns the manual setup into one window: pick your Online-Fix `.zip` once, and it downloads SteamCMD, installs the Valheim dedicated server, applies the fix, launches the server, backs up your world, and gives you a public address to share with friends.

![ValheimBench Server Library](docs/screenshots/library.png)

## Features

- **Server library** — manage multiple server profiles, see live status, search and filter (All / Online / Offline), switch between grid and detailed views, and boot a server without opening its workspace.
- **One-time setup** — pick your Online-Fix archive once. ValheimBench downloads SteamCMD, installs the dedicated server (`896660`, `-beta default_old`) and applies the fix automatically.
- **Full server control** — Start, Stop, Restart and Force kill from the header, with a live console, graceful saves on stop, and optional crash auto-restart.
- **Public address for friends** — built-in playit.gg linking gives your server a permanent `name.gl.at.ply.gg:port` address; no port forwarding or public IP needed. Copy it from the Dashboard with one click.
- **Backups built in** — the world is backed up before every start and before every restore, and you can create or restore backups on demand.
- **Start script editor** — inspect, edit and sync `start_headless_server.bat` for manual use. (The app launches `valheim_server.exe` directly and never runs the `.bat`.)
- **Portable data** — profiles, worlds, logs, SteamCMD and the server stay in `data/` and `server/` next to the app.

## Download and install

Get the latest release from the [Releases page](../../releases/latest).

### Installer (recommended)

1. Download `ValheimBenchSetup-1.0.0.exe` (or the newest `ValheimBenchSetup-*.exe`).
2. Run it — no administrator rights are needed.
3. Start **ValheimBench** from the Start Menu shortcut or the optional Desktop shortcut (unchecked by default).

The installer:

- Installs per-user into `%LOCALAPPDATA%\Programs\ValheimBench`.
- Registers **ValheimBench** in **Settings → Apps** with its own uninstaller, and offers to launch the app when setup finishes.
- Keeps your data in `data\` and `server\` inside the install folder. Reinstalling or upgrading over it keeps your profiles and worlds.
- Asks during uninstall whether to also delete `data\` and `server\`. Choosing **No** keeps them for a future reinstall; silent uninstall keeps them by default.

### Standalone app

`ValheimBench.exe` is also attached to Releases and included in the installer. It runs without setup and creates `data\` and `server\` next to itself, so keep it in a writable folder (not `C:\Program Files`). Python is not required.

> The builds are not code-signed, so Windows SmartScreen may show *"Windows protected your PC"*. Choose **More info → Run anyway**.

### Requirements

- 64-bit Windows 10 (version 1809 or newer) or Windows 11. ARM64 devices work through x64 emulation; 32-bit Windows is not supported.
- An internet connection for the first server install (SteamCMD and the dedicated server) and for playit.gg linking.
- Steam installed and signed in — the Online-Fix server needs it, and ValheimBench opens Steam automatically if it isn't running.
- Your own Online-Fix Valheim `.zip` archive. Game files and the Online-Fix archive are not bundled.

## Quick start

1. Launch ValheimBench and click **+ New Server**.
2. On the **Settings** tab, adjust the server name, world name, password, port or **Server folder** if you want. Click **Save settings** — valid edits are also saved automatically when you leave the tab or start the server.
3. Open the **Dashboard**. Under **Setup**, click **Choose Online-Fix .zip…** and select your Online-Fix archive. ValheimBench downloads SteamCMD, installs the dedicated server and applies the fix — wait until steps 1 and 2 show **Installed** and **Applied**.
4. Click **Link playit.gg** and approve the link in the browser page that opens. This is a one-time step; the key is saved in `data/playit`.
5. Click **Start** in the header. ValheimBench backs up the world, launches the server, and brings the public address online. Copy the address from the **Public address** card and send it to your friends.

Friends join through **Valheim → Join Game → Join IP** and paste the address (for example `mead-hall.gl.at.ply.gg:24560`). On the same PC, connect to `127.0.0.1:2456`.

## What ValheimBench automates

1. **SteamCMD** — downloaded automatically on first use, or point to an existing `steamcmd.exe` in Settings. ValheimBench handles SteamCMD's first-run self-update (the bootstrapper updates itself and exits with code 7 before the real client runs) and retries transient download failures.
2. **Dedicated server install** — installs Valheim dedicated server, Steam app `896660`, branch `-beta default_old` (1.0.21, matching the Online-Fix client), into the selected server folder (`server/` by default).
3. **Online-Fix apply** — extracts your `.zip` and copies the `valheim_Data\Managed` and `valheim_Data\Plugins` payload plus `steam_api64.dll`, `winhttp.dll`, `winmm.dll`, `dlllist.txt`, `BepInEx` and the other included files. Replaced files are backed up as `.orig`; `valheim_server.exe` is never overwritten. It makes `valheim_Data\Managed` a real folder of hard links to every file in `valheim_server_Data\Managed` (copies only if the filesystem refuses links) and writes `steam_appid.txt` with `892970`. `dlllist.txt` is placed in the server root because the Online-Fix loader reads it from there.
4. **Launch** — before starting, ValheimBench checks the `valheim_Data\Managed` folder, converts an old junction to the hard-linked folder, re-creates missing links and refreshes links after SteamCMD updates files, so the server always reads the managed DLLs from its own `valheim_server_Data\Managed`. A real folder is used instead of a junction because processes started by the installer inherit Windows RedirectionGuard, which blocks non-admin junctions and made the loader fail. It then starts `valheim_server.exe` directly with `-nographics -batchmode`, server name, port, world, password, `-public 0` or `-public 1`, `-savedir` pointing at the profile's save folder, `-logFile`, extra arguments, and `-crossplay` only when enabled. It opens regular Steam automatically if needed and never runs `start_headless_server.bat`. If the Online-Fix loader shows a `Failed to load ...` error dialog right after launch, ValheimBench closes it, re-checks the layout and retries the launch automatically (up to two times) before reporting the error in the Console tab.
5. **Public address (playit.gg)** — clicking **Link playit.gg** registers the claim, opens the approval page, and finishes linking in the background as soon as you approve it. The playit.gg agent runs hidden and is managed with the server. Your permanent `name.gl.at.ply.gg:port` address is shown in the Dashboard with a **Copy address** button and stays the same between sessions.
6. **Backups and recovery** — a world backup is taken before each start and before each restore. If the server crashes and auto-restart is enabled, it is relaunched after the restart delay, up to 5 times in 10 minutes.

## Using ValheimBench

### Server Library (Home)

- Sidebar shows **Total Servers** and **Active Now** counters, **Quick Filters** (All servers / Online / Offline), **View mode** (Grid View / Detailed) and a pinned **Settings** shortcut.
- The header has the server count, a search box and **+ New Server**. Search matches profile name, server name, world name and port.
- Each card shows status: a pill when the server is live, starting, stopping, installing or crashed, and a play button for stopped profiles. Clicking a card opens that server's Dashboard; the play button boots it without leaving the library.
- In **Detailed** view, rows show the status pill, trash button and **Boot** button directly.
- The trash button opens a confirmation dialog with two options:
  - **Delete Profile Only** — removes the profile from ValheimBench and keeps every file on disk.
  - **Delete Profile & Files** — also removes the save folder, instance logs, backups and a custom server folder. The default server folder and folders shared with another profile are never deleted.
- An empty library shows **No servers yet** with a **NEW SERVER** button; a search with no matches shows **NO MATCHES FOUND**.

### Server workspace

- The sidebar has **Back to Library**, the profile name and status pill, and tabs: **Dashboard**, **Console**, **Start script**, **Backups**, **Settings**.
- Double-click the profile name in the sidebar to rename it, or use **Rename…** in Settings.
- The header shows the current tab, **Start / Stop / Restart / Force kill**, and a second line with PID, uptime, UDP port and world name (or the current setup task).
  - **Start** checks that Steam is running, creates a pre-start backup, then launches the server.
  - **Stop** sends `save` and `exit` for a graceful shutdown, falling back to ending the process if the server does not exit in time.
  - **Restart** stops and starts the server.
  - **Force kill** terminates the server process immediately.

### Dashboard

- **Public address** card: shows the playit.gg link status, the permanent address with **Copy address**, the **Start with the server** toggle, and controls to turn the tunnel off/on or unlink playit.gg. Choose **Link playit.gg** once; after approval the card updates automatically.
- **Setup** card: three steps — Dedicated server, Online-Fix files, Launch — with **Choose Online-Fix .zip…** (or **Re-apply .zip…** after a successful apply). Setup runs in the background with progress in the task bar and can be cancelled.
- **Direct Connect**: copy-ready addresses for **This PC** (`127.0.0.1:<port>`), **LAN / VPN** and **Public (playit.gg)**.
- **Quick Actions**: open the server, logs, save or backups folder; back up the world now; copy the LAN address.

### Console

- Live output from the server, SteamCMD and playit.gg.
- Type a server command and press Enter — for example `save`, `exit`, `say hello`, `kick <name>` or `ban <name>`. Use ↑ / ↓ for command history.

### Start script

- Edits `start_headless_server.bat` in the server folder.
- **Save script** (or `Ctrl+S`) writes the file with Windows CRLF line endings and keeps the previous version as `start_headless_server.bat.bak`.
- **Reload** re-reads the file from disk and discards unsaved edits; **Open folder** opens the server directory.
- **Sync from settings** regenerates the script from the saved profile (server name, port, world, password, public, crossplay, extra arguments and save directory).
- This tab is a manual helper only. The stock file's `-password "secret"` has no effect on ValheimBench, because the app launches the server itself from the saved Settings.

### Settings

- Options: **List on the Steam server browser (`-public 1`)**, **Crossplay (`-crossplay`)**, **Auto-restart after a crash**, **Start the playit.gg public address with the server**.
- Fields: **Server name**, **World name** (1–32 characters: letters, numbers, `_` or `-`, no spaces), **Password** (at least 5 characters, no spaces or quotes), **Port (UDP)** (1024–65535; the server uses the port and the next two), **Extra server arguments**, **Restart delay** (1–600 seconds), **Server folder**, **SteamCMD path**, and **Environment variables** (one `KEY=VALUE` per line).
- **Save settings** stores changes; **Revert** reloads the last saved values. Saved changes take effect the next time the server starts. Valid unsaved edits are also saved automatically when you switch tabs, return to the library, click **Start** / **Restart** / a library play button, or choose an Online-Fix `.zip`; invalid fields keep you on the Settings tab until they are fixed.
- **Server folder** can point at any folder that contains `valheim_server.exe`. Setup installs SteamCMD's dedicated server into that folder and applies the fix there, and the launcher uses the saved folder — a custom path is never replaced by the default `server/` folder.
- The info card shows the save folder, Online-Fix archive and apply time, and SteamCMD location, with **Rename…** and **Delete Profile…** buttons.
- The tab scrolls when the window is small.

### Backups

- Backups are created automatically before every start and before every restore. **Back up now** creates one on demand.
- **Restore selected** replaces the current world with the chosen backup and creates a safety backup of the current world first. The server must be stopped to restore.
- **Delete selected** removes a backup, and **Open folder** opens the backup directory.

### Auto-restart

- When enabled, a crashed server restarts after the configured delay, up to 5 times within 10 minutes. After that, auto-restart pauses and the status shows **Crashed** so you can check the Console.

## Defaults and joining

| Setting | Default |
| --- | --- |
| Profile name | first free `Valheim Server N` |
| Server name | `Valheim Server` |
| World name | `Dedicated` |
| Password | `valheim` |
| Port (UDP) | `2456` (uses ports 2456–2458) |
| Listed on Steam server browser | off (`-public 0`) |
| Crossplay | off |
| Auto-restart / restart delay | on / 10 seconds |
| Start playit.gg with server | on |
| Save folder | `data/instances/<profile id>/savedir` |
| Logs | `data/instances/<profile id>/logs` |

- **Join password** is the **Password** field in Settings — type it exactly, case-sensitive, with no spaces. The server name is not the password.
- **Why "wrong password" appears:** the stock `start_headless_server.bat` contains `-password "secret"`, but ValheimBench does not run that batch file. The server uses the Settings password (`valheim` by default). On a mismatch the server log shows `has wrong password` and `ErrorPassword`.
- **Changing settings:** after editing the password or other options, click **Save settings**, then **Restart** (or **Stop → Start**). Changes apply on the next launch.
- With **List on the Steam server browser** enabled (`-public 1`), Valheim also rejects passwords shorter than 5 characters or passwords contained in the world name.
- **Connecting:** same PC uses `127.0.0.1:<port>`; LAN or VPN friends use the **LAN / VPN** row; everyone else uses the playit.gg address. Friends paste the `host:port` address into **Valheim → Join Game → Join IP**.

## Public address (playit.gg)

- Click **Link playit.gg** once, approve the link in the browser, then start the server. The app registers the claim before opening the browser, so the approval page is ready instead of showing "Agent is offline".
- With **Start with the server** checked, the hidden playit.gg agent starts with the server and the public address comes online automatically. The address stays the same between sessions and across server restarts.
- Use **Turn off public address** to stop sharing while keeping the server running, or **Unlink playit.gg** to disconnect the PC. If a saved link becomes invalid, ValheimBench clears it so **Link playit.gg** is available again. Transient network and rate-limit errors while creating the tunnel are retried.

### Why not a Cubi-style custom subdomain?

Cubi's `name.play.ariser.app` addresses are created by a Cloudflare Worker that writes `_minecraft._tcp` **SRV records** — a DNS feature that only the Minecraft Java client looks up. Valheim runs on UDP and never queries SRV records, so a `*.play.ariser.app` subdomain cannot point Valheim clients at your server. The playit.gg address (`name.gl.at.ply.gg:port`) is the Valheim equivalent: free, fixed between sessions, and copyable with one click. (playit.gg's own "Custom Domain" is a paid add-on and still needs the `:port` suffix for UDP.)

## Data and portability

ValheimBench keeps everything next to the executable (or in the install folder):

| Path | Contents |
| --- | --- |
| `data/config.json` | Profiles and settings, including saved profile passwords |
| `data/instances/<profile id>/savedir` | World saves |
| `data/instances/<profile id>/logs` | Server logs |
| `data/backups/<profile id>` | World backups |
| `data/steamcmd` | Downloaded SteamCMD |
| `data/playit` | playit.gg agent and `agent.secret` key |
| `server/` | Dedicated server files and applied Online-Fix files (default server folder) |

- The packaged app is portable: stop the server and close ValheimBench, then copy or move the whole folder to keep profiles, worlds, backups and server files. Uninstalling asks before deleting `data/` and `server/`.
- Don't commit or share `data/` or `server/`: they can contain profile passwords, playit.gg credentials and large server files. The repository's `.gitignore` excludes both folders and locally built executables.
- When running from source, `data/` and `server/` are created in the repository root.

## Build from source

### Requirements

- Windows 10/11 x64 with Python 3.10 or newer (including tkinter, which is part of the python.org Windows installer).
- PyInstaller: `python -m pip install --upgrade pyinstaller`
- Inno Setup 6.7+ (`ISCC.exe`) to build the installer — default install location or on `PATH`.

### Run from source

```powershell
# windowed launch, no console
Start ValheimBench.bat

# or run the launcher directly
python ValheimBench.pyw
```

The app uses only the Python standard library at runtime; PyInstaller is needed only to package the `.exe`.

### Tests

```powershell
$env:VALHEIMBENCH_SKIP_STEAM = '1'
python -m unittest tests.test_bench tests.test_runtime
```

`VALHEIMBENCH_SKIP_STEAM=1` stops UI smoke tests from requiring a running Steam client. All 50 tests should pass.

### Build the app and installer

```powershell
# Rebuild ValheimBench.exe, then ValheimBenchSetup-1.0.0.exe.
powershell -NoProfile -ExecutionPolicy Bypass -File installer\build_installer.ps1

# Recompile only the installer using the existing ValheimBench.exe.
powershell -NoProfile -ExecutionPolicy Bypass -File installer\build_installer.ps1 -SkipApp
```

Pass `-Python <path-to-python.exe>` if Python isn't on `PATH`. The script generates `assets\ValheimBench.ico` if it is missing, finds `ISCC.exe` in the standard Inno Setup 6 locations or on `PATH`, and removes the temporary `build\` folder afterwards.

Or run the individual steps from the repository root:

```powershell
$root = (Get-Location).Path

python -m PyInstaller --noconfirm --clean --onefile --windowed --name ValheimBench `
  --distpath . --workpath build --specpath build --paths . --collect-submodules vb `
  --icon "$root\assets\ValheimBench.ico" --version-file "$root\installer\version_info.txt" ValheimBench.pyw

ISCC.exe installer\ValheimBench.iss
```

`installer\make_icon.ps1` regenerates `assets\ValheimBench.ico` from the emerald rune-shield mark. The build outputs — `ValheimBench.exe`, `ValheimBenchSetup-1.0.0.exe` and the `build\` folder — are ignored by Git; attach the release binaries to GitHub Releases.

## Project structure

```text
ValheimBench/
├─ ValheimBench.pyw          # windowed launcher
├─ Start ValheimBench.bat    # finds Python and launches the source build
├─ vb/
│  ├─ ui.py                  # Tkinter interface (library, workspace, dialogs)
│  ├─ server.py              # server lifecycle, console, backups, tunnel management
│  ├─ fixer.py               # Online-Fix archive extraction and apply
│  ├─ steamcmd_tool.py       # SteamCMD bootstrap and dedicated server install
│  ├─ playit.py              # playit.gg claim flow, tunnel API, agent
│  └─ store.py               # profiles, config.json, backups
├─ assets/
│  └─ ValheimBench.ico       # generated rune-shield icon
├─ installer/
│  ├─ ValheimBench.iss       # Inno Setup script
│  ├─ build_installer.ps1    # builds the app and installer
│  ├─ make_icon.ps1          # generates the .ico from the logo
│  └─ version_info.txt       # exe version metadata
├─ tests/
│  ├─ test_bench.py          # store, fixer, SteamCMD, playit.gg API/tunnel logic
│  ├─ test_runtime.py        # lifecycle, setup pipeline, link flow, UI smoke tests
│  └─ fixtures/              # fake server and SteamCMD executables for tests
├─ docs/screenshots/         # README screenshots (demo profiles)
├─ .gitignore
└─ README.md
```

## Notes

- The first setup needs internet access to download SteamCMD and the Valheim dedicated server. The dedicated server is installed from the `default_old` branch (1.0.21) to match the Online-Fix client.
- Your Online-Fix archive is not included; use your own `.zip` file. ValheimBench never overwrites `valheim_server.exe`.
- If the app shows `Failed to load ...\valheim_Data\Managed\com.rlabrecque.steamworks.net.dll`, check that **Server folder** in Settings points at the folder that actually contains `valheim_server.exe` (the default is `server/` next to `ValheimBench.exe`) and that the profile is saved. Starting the server now repairs the `valheim_Data\Managed` folder automatically: an old junction or symlink is replaced by a real folder of hard links to `valheim_server_Data\Managed` (no reparse point, so RedirectionGuard cannot block it), missing links are recreated and links to outdated DLLs are refreshed. Setup always installs into the saved **Server folder**. If the error dialog appears once right after setup, the app closes it and retries the launch automatically; if it still appears, re-apply the Online-Fix `.zip` from the Dashboard setup card.
- ValheimBench is an unofficial companion tool and is not affiliated with Iron Gate Studio, Coffee Stain, Steam, playit.gg, or the Online-Fix team.
