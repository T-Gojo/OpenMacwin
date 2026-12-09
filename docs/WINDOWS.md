# MacWinShare on Windows

Complete setup for a Windows 10 or 11 machine, from nothing installed to copying
and pasting with your Mac.

There are two ways in:

| | [**Installer**](#installer-recommended) | [From source](#from-source) |
|---|---|---|
| Python needed on the PC | no | yes, 3.8+ |
| Firewall rules | added for you | prompt, or run elevated |
| Starts at sign-in | tick a box | one command |
| Pairing code | typed during setup | one command afterwards |
| Updating | run the new installer | `git pull` |

The installer is the one to use unless you are developing MacWinShare itself.

---

## Installer (recommended)

### Get `MacWinShare-<version>-Setup.exe`

The installer is built on Windows, because PyInstaller freezes the interpreter it
runs under and cannot cross-compile — a Mac cannot produce a Windows `.exe`. Two
ways to get one:

* **From CI.** Push to `main` (or run the *Windows installer* workflow by hand)
  and download the `MacWinShare-<version>-Setup` artifact from the run. Tagging
  `v1.0.1` and pushing the tag also attaches it to a GitHub release.
* **Build it on the PC.** Copy the project across, then in PowerShell from the
  project root:

  ```powershell
  powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
  ```

  This needs Python and [Inno Setup](https://jrsoftware.org/isdl.php) 6.3+
  (`winget install JRSoftware.InnoSetup`) **on the build machine only**. The
  finished installer carries its own Python.

### Run it

1. Get the pairing code from the Mac first — you can paste it straight into
   setup:

   ```bash
   # on the Mac
   ./mws pair
   ```

2. Run `MacWinShare-<version>-Setup.exe` and accept the UAC prompt. It needs
   administrator rights for two things: writing to `Program Files`, and adding
   the firewall rules.

3. Paste the pairing code when setup asks. Leave it blank to pair later from
   **Start Menu → MacWinShare → Pairing code**.

4. Leave both tick boxes on:
   * *Start MacWinShare automatically when I sign in*
   * *Allow MacWinShare through Windows Firewall on private networks*

5. Finish with **Start MacWinShare now** ticked.

That is the whole setup. Copy something on the Mac and paste it on the PC.

### What it puts where

| | |
|---|---|
| Program | `C:\Program Files\MacWinShare\` |
| Your config and log | `%USERPROFILE%\.macwinshare\` |
| Received files | `%USERPROFILE%\MacWinShare\Received\` |
| Start at sign-in | `%APPDATA%\...\Startup\MacWinShare.vbs` |
| Firewall rules | `MacWinShare (TCP)` 45789, `MacWinShare discovery (UDP)` 45788, private + domain profiles |

The config lives in your profile, not in `Program Files`, so reinstalling or
upgrading never loses your pairing code — and uninstalling deliberately leaves it
and your received files alone.

### Start Menu entries

The installer creates a **MacWinShare** folder holding:

* **MacWinShare** — start the bridge in the background
* **Pairing code** — show this PC's code and fingerprint
* **Status and devices** — what is connected right now
* **Restart MacWinShare** — apply changed settings
* **Diagnostics** — the `doctor` check
* **View log**

`mws.exe` is in the program folder for everything else. To use it from any
PowerShell window without typing the full path:

```powershell
$env:Path += ";C:\Program Files\MacWinShare"
mws status
```

### Uninstalling

Settings → Apps → MacWinShare → Uninstall. It stops the daemon, removes the
Startup entry and deletes both firewall rules. Your config, log and received
files stay in `%USERPROFILE%` — delete `%USERPROFILE%\.macwinshare` by hand if
you want them gone.

---

## From source

Use this if you are changing MacWinShare's code. It is the older path and needs
Python on the PC.

### The short version

From the `MacWinShare` folder, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File install\install_windows.ps1
.\mws pair "PASTE-THE-CODE-FROM-YOUR-MAC"
```

Then sign out and back in, which starts it in the background. Or start it now
without logging out:

```powershell
wscript "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\MacWinShare.vbs"
```

> If PowerShell does not recognise `.\mws`, use `.\mws.cmd` or
> `python run.py` instead — all three are equivalent.

Allow the Windows firewall prompt on **Private networks**. Then check the two
machines can see each other:

```powershell
.\mws peers
```

---

### 1. Install Python

Windows does not ship with Python. Check whether you already have it:

```powershell
python --version
```

If that prints `Python 3.8` or newer, skip ahead. If it opens the Microsoft Store
or errors, install Python properly:

1. Download from <https://www.python.org/downloads/>
2. Run the installer
3. **Tick "Add python.exe to PATH"** on the first screen — this is the step
   everyone misses, and everything afterwards fails without it
4. Click *Install Now*

Close and reopen PowerShell, then confirm:

```powershell
python --version
```

> **Avoid the Microsoft Store version of Python.** It runs in a sandbox that
> restricts access to other applications, which is exactly what a clipboard tool
> needs. If `python --version` opens the Store, install from python.org instead.

### 2. Get the project onto the PC

Copy the whole `MacWinShare` folder to the Windows machine — USB stick, network
share, `git clone`, whatever suits. Everything lives in that one folder.

Open PowerShell **in that folder**. The quickest way: open the folder in File
Explorer, click the address bar, type `powershell`, press Enter.

Confirm you are in the right place — this should list `run.py`:

```powershell
dir run.py
```

### 3. Run the installer

```powershell
powershell -ExecutionPolicy Bypass -File install\install_windows.ps1
```

`-ExecutionPolicy Bypass` is needed because Windows blocks unsigned scripts by
default. It applies only to this one command and changes nothing permanently.

The installer will:

- find your Python and check it is 3.8+
- install the two dependencies, `cryptography` and `Pillow`
- add firewall rules, **if** you are running as Administrator (see below)
- run the diagnostics
- register the app to start at login
- print this machine's **pairing code**

### Options

| Flag | Effect |
| --- | --- |
| `-Elevate` | Reminds you the firewall step needs an already-elevated PowerShell. |
| `-NoAutostart` | Install everything but do not start at login. |

### About the firewall

Two things need to reach this PC: **TCP 45789** for transfers and **UDP 45788**
for discovery.

- **Run PowerShell as Administrator** and the installer adds the rules for you,
  named `MacWinShare (TCP)` and `MacWinShare discovery (UDP)`, scoped to private
  and domain networks.
- **Run it normally** and the installer leaves the firewall alone. Windows will
  instead pop up *"Allow Python to communicate on these networks"* the first time
  the daemon starts. **Tick "Private networks" and click Allow.**

If you dismissed that prompt by accident, re-run the installer as Administrator.

To add the rules by hand in an Administrator PowerShell:

```powershell
New-NetFirewallRule -DisplayName "MacWinShare (TCP)" -Direction Inbound `
  -Action Allow -Protocol TCP -LocalPort 45789 -Profile Private,Domain
New-NetFirewallRule -DisplayName "MacWinShare discovery (UDP)" -Direction Inbound `
  -Action Allow -Protocol UDP -LocalPort 45788 -Profile Private,Domain
```

### 4. Pair with the Mac

Both machines must hold the same pairing code. It is the encryption key: a
machine with a different code cannot decrypt anything, so the two silently ignore
each other.

On the **Mac**, get its code:

```bash
./mws pair
```

On **Windows**, set the same code:

```powershell
.\mws pair "ABCDE-FGHIJ-KLMNP-QRSTU"
```

Use the code your own Mac printed, not the example above.

Changing the code needs a restart to take effect:

```powershell
.\mws stop
.\mws start
```

Now confirm both machines print the **same fingerprint**:

```powershell
.\mws status
```

```bash
# on the Mac
./mws status
```

The `fingerprint:` lines must match exactly. If they differ, the code was not
entered identically, and nothing will sync.

### 5. Confirm the bridge

```powershell
.\mws peers
```

This is the command to reach for whenever syncing is not working. It listens for
other machines and distinguishes the three failures that otherwise look
identical:

- **Nothing heard** — the Mac's daemon is not running, the machines are on
  different networks, or a firewall is dropping traffic.
- **Heard but undecryptable** — the Mac is right there, but the pairing codes
  differ. Redo step 4.
- **Heard and decrypted, TCP unreachable** — discovery works; the firewall is
  blocking port 45789.

When it works you will see something like:

```
Found:
  Mac [192.168.1.42] (macos) - TCP 45789 reachable
```

### Do I need to keep a window open?

**No.** One background process runs per machine, with no console window and
nothing to keep open. But there is a catch worth understanding.

`mws start` runs the daemon **in the foreground** — it prints "Ctrl+C to stop" and
holds that window. Close the window and the daemon dies with it. That mode is for
watching the log live while debugging, not for normal use.

For normal use the daemon is started by Windows at login, from the Startup entry
the installer created. It launches `pythonw.exe`, which has no console window at
all, so nothing appears on the taskbar and nothing needs to stay open.

So after installing, pick one:

| | |
| --- | --- |
| **Sign out and back in** | The Startup entry fires. Cleanest option. |
| **Start it now, backgrounded** | `wscript "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\MacWinShare.vbs"` — this is exactly what login does. |
| **Start it in the foreground** | `.\mws start` — keep the window open. Useful for watching what happens. |

Confirm it is running in the background, from a fresh window:

```powershell
.\mws status
```

`state: running (pid ...)` means it is up. You can close every terminal and it
keeps going.

To check it is registered to start at login, press <kbd>Win</kbd>+<kbd>R</kbd>,
enter `shell:startup`, and look for `MacWinShare.vbs`.

### 6. Use it

Nothing to launch. Copy on either machine, paste on the other.

- Copy text on the Mac with <kbd>⌘</kbd>+<kbd>C</kbd>, paste on Windows with
  <kbd>Ctrl</kbd>+<kbd>V</kbd>
- Copy files in Finder, paste in Explorer — the real files arrive, not their names
- Screenshots and images work in both directions

Incoming files also land in `%USERPROFILE%\MacWinShare\Received`, so a failed
clipboard hand-off never loses the transfer.

---

## Being controlled from the Mac

MacWinShare can forward the Mac's keyboard and mouse to this PC — a software KVM.
Push the pointer off the left edge of the Mac's screen and it appears at the right
edge of this machine's screen, with the Mac's keyboard driving it.

### Windows setup: one step

**Make sure this PC is up to date.** The part that replays keyboard and mouse
events lives here, and it did not exist in earlier versions. Until the PC is
updated it receives the input messages, does not recognise them, and silently
ignores them — the clipboard keeps working, so nothing looks broken while nothing
happens.

*Installer build:* run the current `MacWinShare-<version>-Setup.exe`. It upgrades
in place and keeps your pairing code.

*Source checkout:* from the `MacWinShare` folder,

```powershell
git pull
.\mws stop
.\mws start
```

No `git`? Replace the folder with a fresh copy from the Mac, keeping
`%USERPROFILE%\.macwinshare\config.json` so the pairing code survives.

That is the whole setup. Specifically, **not** needed:

| | |
| --- | --- |
| Extra Python packages | Input is injected with `SendInput` through `ctypes`, which is part of the standard library. |
| Enabling anything | `input_accept` already defaults to `true`. |
| New firewall rules | Input rides the connection the clipboard already uses on TCP 45789. If the clipboard works, this will too. |
| Administrator | Only for controlling elevated windows — see below. |

### Which changes need updating here?

Input sharing is split across the two machines, and where a change lands decides
whether this PC has to be updated. The rule:

| Change is about | Lives on | Update the PC? |
| --- | --- | --- |
| Where the pointer crosses, edge and corner behaviour | Mac | No |
| Pointer speed, scroll speed, zoom speed | Mac | No |
| **What a keystroke or gesture turns into here** | **PC** | **Yes** |
| Clipboard sync | Both, independently | Recommended |

The tell is whether a feature needs this machine to *do* something new. Pointer
speed is just different numbers in messages the PC already understands. Keyboard
shortcut translation and pinch-to-zoom are new instructions it has to know how to
carry out.

The failure mode is quiet, which is the annoying part: unknown instructions are
ignored rather than reported, so the pointer keeps working and only the new
feature is silently missing. When in doubt:

```powershell
git pull
.\mws stop
.\mws start
```

Then confirm the version that is running here understands them — push the pointer
over from the Mac and look for the translation note:

```powershell
.\mws log -n 20
# this machine is now being controlled remotely (Mac shortcut translation on)
```

If that line says nothing about shortcut translation, this PC is on an older
version and both shortcut translation and pinch-to-zoom will do nothing.

### Confirm the PC is ready

```powershell
.\mws log -n 20
```

Look for:

```
ready to be controlled from another machine
```

That line means the injector loaded. If it is missing, the update did not take
effect — check `.\mws status` shows the daemon actually restarted.

You can also confirm from the Mac side, which is the more useful check because it
proves the two agree on this screen's size:

```bash
./mws log -n 30 | grep "remote screen"
# remote screen is 2560x1440
```

**If that line never appears, this PC has not been updated.** The Mac then falls
back to assuming 1920×1080, and the pointer will land in the wrong place on any
other resolution — near the middle instead of the edge, or off the bottom of the
screen.

### Multiple monitors

Handled, with one consequence worth knowing. The PC reports its whole *virtual
desktop* — every monitor combined — so crossing over from the Mac puts the pointer
at the far right edge of the **rightmost** display, and the Mac's screen height is
mapped across the full virtual height. With displays of different sizes or an
unusual arrangement, the vertical position where you arrive may not be where you
expect. Coming back always works: keep going left.

### Getting back to the Mac

It takes two movements, deliberately. Slide the pointer into the **right** edge of
this screen — the side facing the Mac — then pause or lift your finger, and push
right again.

One continuous sweep parks against the edge and stays here, so working near the
right edge cannot throw control back unexpectedly. And you never have to cross the
whole screen to get home: the left edge is the far side, and the pointer simply
stops there.

All of it is configured on the Mac, including how long a pause counts as letting
go (`input_gesture_gap`).

### Pointer feels slow on this screen

Adjust it **on the Mac**, not here:

```bash
./mws config --set input_pointer_speed=1.6
./mws stop && ./mws start
```

Changing Windows' own mouse speed or acceleration will not help. The Mac sends
absolute cursor positions, so Windows is placing the pointer at a coordinate
rather than moving it — there is no relative motion for those settings to act on.
Display scaling is also unrelated: it changes how large things are drawn, not how
far the pointer travels.

Nothing needs restarting on this PC for a speed change.

### Other things worth knowing

- **Mac shortcuts are translated for you**, on by default. ⌘C and ⌘V arrive as
  Ctrl+C and Ctrl+V, and the ones needing a different key are converted too: ⌘←
  becomes Home, ⌥← becomes Ctrl+←, ⌘Tab becomes Alt+Tab, ⌘Q becomes Alt+F4, and
  ⌃V (Mac Control+V) becomes **Win+V** to open Windows Clipboard History (make
  sure Clipboard History is switched on under *Settings → System → Clipboard*, or
  `HKCU:\Software\Microsoft\Clipboard\EnableClipboardHistory = 1`). The full table
  and the on/off switch are in
  [the macOS guide](MACOS.md#keyboard-keep-using-mac-shortcuts) — it is configured
  entirely on the Mac and sent over on each crossing, so nothing to set up here.
- **Mac <kbd>Fn</kbd> voice dictation pastes straight into Windows.** Holding
  <kbd>Fn</kbd> (push-to-talk) or double-tapping <kbd>Fn</kbd> (hands-free lock)
  on the Mac runs Wispr Flow / macOS Dictation using the Mac's microphone, streams
  the finished transcript to this PC, sets the Windows clipboard, and immediately
  pastes (<kbd>Ctrl+V</kbd>) into whichever Windows text field has focus — without
  typing into any open window on the Mac.
- The Mac's own Control key still behaves as a plain Control (aside from ⌃V →
  Win+V), so Windows shortcuts keep working alongside the Mac ones.
- Modifier keys still held when control returns to the Mac are released
  automatically, so you cannot be left with a stuck <kbd>Ctrl</kbd>.
- The PC's own keyboard and mouse keep working the whole time.
- **Pinch to zoom works.** Windows has no pinch gesture, so a pinch on the Mac's
  trackpad is delivered here as Ctrl+wheel — which is how Windows zooms. Browsers,
  editors, Explorer and Office all respond to it. Two-finger double tap sends a
  few steps in one go. Speed is set on the Mac with `input_zoom_speed`. macOS
  permits apps to observe a pinch globally but not cancel it, so an app visible
  on the Mac may also react.
- **Other trackpad gestures are not forwarded.** Two-finger rotate, three- and
  four-finger swipes, Mission Control and Launchpad have no Windows equivalent to
  translate to. macOS may still handle those locally because they are AppKit
  gestures rather than events an input tap can suppress.
- Scroll direction follows the Mac's setting. If it feels inverted, that is the
  Mac's "natural scrolling" preference coming through.
- **Scroll speed is set on the Mac**, with `input_scroll_speed`. Windows' own
  scroll setting ("lines to scroll per notch") does still apply on top, so either
  can be adjusted — but the Mac side is where trackpad movement is converted into
  notches in the first place.

To refuse remote control entirely:

```powershell
.\mws config --set input_accept=false
.\mws stop
.\mws start
```

### What cannot work

Windows deliberately blocks injected input in a few places, and no application can
work around it:

- **UAC prompts, the lock screen, and the Ctrl+Alt+Del screen.** These live on a
  separate secure desktop. This is what prevents malware from clicking "Yes" on
  its own elevation prompt.
- **Apps running as administrator**, such as Task Manager, while this daemon is
  not elevated. User Interface Privilege Isolation blocks input from a
  lower-integrity process. Running the daemon elevated fixes it, at the cost of
  running it with more privilege than it otherwise needs.

In both cases the physical keyboard on the PC still works normally.

## Everyday commands

Run these from the `MacWinShare` folder.

```powershell
.\mws status          # running? paired? recent transfers?
.\mws peers           # which other machines can this PC see?
.\mws log -n 40       # what just happened
.\mws stop            # stop the daemon
.\mws start           # start it again
.\mws doctor          # check this machine's setup
```

Send something without touching the clipboard:

```powershell
.\mws send "%USERPROFILE%\Desktop\report.pdf"
.\mws send --text "just this string"
.\mws send                                   # send the current clipboard
```

`.\mws` is a small wrapper (`mws.cmd`) around `python run.py`. The folder also
contains an extensionless `mws` script for macOS and Linux, so if PowerShell does
not resolve `.\mws`, name the extension explicitly:

```powershell
.\mws.cmd status
```

Or skip the wrapper entirely — the long form works identically everywhere:

```powershell
python run.py status
```

## Start at login

Both installers set this up, as does `mws autostart install`. It writes a small
script to your Startup folder:

```
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\MacWinShare.vbs
```

It is a `.vbs` rather than a batch file so no console window flashes on the
screen at login, and it launches `pythonw.exe` so nothing appears in the taskbar.
No administrator rights are involved.

```powershell
.\mws autostart status       # is it registered?
.\mws autostart install      # register it
.\mws autostart uninstall    # remove it
```

To confirm by hand, press <kbd>Win</kbd>+<kbd>R</kbd>, enter `shell:startup`, and
look for `MacWinShare.vbs`.

## Where things live

Identical for both install methods: the config is keyed to your user profile, not
to where the program happens to sit.

| What | Path |
| --- | --- |
| Settings and pairing code | `%USERPROFILE%\.macwinshare\config.json` |
| Log | `%USERPROFILE%\.macwinshare\macwinshare.log` |
| Received files | `%USERPROFILE%\MacWinShare\Received` |
| Start-at-login script | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\MacWinShare.vbs` |

`config.json` contains the pairing code in plain text. Treat it like a password:
anyone who has it can read everything you copy.

## Settings

```powershell
.\mws config                              # show everything
.\mws config --set device_name="Work PC"
.\mws config --set sync_images=false      # text and files only
.\mws config --set max_payload_mb=512     # allow larger transfers
.\mws config --set receive_enabled=false  # send only, never accept
```

Useful ones:

| Setting | Default | Notes |
| --- | --- | --- |
| `sync_text`, `sync_images`, `sync_files` | `true` | Turn off a category entirely. |
| `send_enabled`, `receive_enabled` | `true` | Make this machine one-way. |
| `max_payload_mb` | `128` | Anything larger is refused and logged. |
| `tcp_port`, `udp_port` | `45789`, `45788` | Change on **every** machine if something else owns the port. |
| `peers` | `[]` | e.g. `192.168.1.42` — for networks where broadcast is blocked. |
| `poll_interval` | `0.25` | Seconds between clipboard checks. A cheap counter read on Windows. |

Changes take effect after `.\mws stop` then `.\mws start`.

---

## Troubleshooting

**`python : The term 'python' is not recognized`**
Python is not on PATH. Reinstall from python.org with *Add python.exe to PATH*
ticked, then reopen PowerShell.

**`running scripts is disabled on this system`**
You left out `-ExecutionPolicy Bypass`. Use the full command in step 3.

**The two machines never find each other.**
Run `.\mws peers` and follow what it reports. In order of likelihood: the
firewall prompt was dismissed, the machines are on different networks (compare
`ipconfig` here with the Mac's address), or the Wi-Fi blocks device-to-device
traffic. Guest and corporate networks very often do this — look for "client
isolation" or "AP isolation". A phone hotspot is the fastest way to rule it out.

**Fingerprints do not match.**
The pairing codes differ. Re-run `.\mws pair "<CODE>"` with the exact code from
the Mac, then stop and start. Codes use no look-alike characters, so there is no
`0`/`O` or `1`/`I` ambiguity to worry about.

**Text syncs, images and files do not.**
Check `.\mws doctor`. On Windows all three should work out of the box; if images
fail, `Pillow` did not install. Re-run the installer.

**Files arrive but pasting into Explorer does nothing.**
Look in `%USERPROFILE%\MacWinShare\Received`. If they are there, the transfer
worked and only the clipboard hand-off failed; the log will say why.

**`cannot listen on TCP 45789`.**
A copy is already running: `.\mws stop`. If something else owns the port, change
it on every machine: `.\mws config --set tcp_port=45999`.

**Nothing in the log at all.**
The daemon is not running. `.\mws status`, then `.\mws start` and read the output
rather than using `--quiet`.

**A big copy never arrived.**
Anything over `max_payload_mb` is refused, with a line in the log saying so.

**The clipboard works, but the Mac's pointer never appears here.**
Almost always this PC running an older version, which ignores input messages
without complaint. `git pull` here, then `.\mws stop` and `.\mws start`, and check
for `ready to be controlled from another machine` in `.\mws log`. If that is
present, the problem is on the Mac: it needs Accessibility and Input Monitoring,
and `./mws log` there will say so.

**The pointer arrives, but in the wrong place.**
The Mac is guessing this screen's size because this PC never advertised it — the
sign of a partial update. Confirm with `./mws log -n 30 | grep "remote screen"` on
the Mac; if there is no such line, restart the daemon here after updating.

**The pointer moves but clicks and keys do nothing in one particular app.**
That app is running as administrator while the daemon is not. Windows blocks input
from a lower-integrity process. Everything else will behave normally.

**Control keeps bouncing between the two machines, or both cursors seem alive.**
Fixed — update both machines. Two separate causes: the tail of a fast swipe
re-crossing the edge straight after control came back, and the Mac's own pointer
still tracking your hand while the PC had control. The Mac's pointer is now hidden
and pinned in place while you are over here.

**Getting back to the Mac means crossing the whole Windows screen.**
Fixed. Control now returns through the **right** edge of the Windows screen, the
side facing the Mac, which is the same edge it arrived through. Previously it
returned via the *left* edge, so you had to drag all the way across. Windows' left
edge is the far side and now simply stops the pointer.

**Control crosses over when reaching for the Apple menu or the Dock.**
Fixed on the Mac side twice over: the top and bottom 80px of the crossing edge are
excluded outright, and crossing anywhere now needs two separate movements rather
than one sweep. Tune with `./mws config --set input_corner_margin=120` on the Mac.

**The pointer will not cross, or crossing takes two tries.**
That is the intended gesture: slide into the edge, pause or lift your finger, then
push again. If the pause feels too fussy, shorten it on the Mac with
`./mws config --set input_gesture_gap=0.1`, or set `0` to cross in a single sweep
the way it used to.

## Uninstall

**Installed with the installer?** Settings → Apps → MacWinShare → Uninstall.
That covers the daemon, the Startup entry and both firewall rules. The rest of
this section is for a source checkout.

```powershell
.\mws stop
.\mws autostart uninstall
```

Then delete the project folder, plus these if you want it fully gone:

- `%USERPROFILE%\.macwinshare` (settings and log)
- `%USERPROFILE%\MacWinShare` (received files)

And the firewall rules, in an Administrator PowerShell:

```powershell
Remove-NetFirewallRule -DisplayName "MacWinShare (TCP)"
Remove-NetFirewallRule -DisplayName "MacWinShare discovery (UDP)"
```

## Security notes

- Everything on the wire is encrypted with AES-256-GCM, keyed from the pairing
  code. Payloads that fail to decrypt are dropped without being parsed.
- The daemon accepts connections from anyone holding the pairing code. On an
  untrusted network, restrict it: `.\mws config --set allow_networks=192.168.1.0/24`.
- Received files are written with sanitised names inside
  `%USERPROFILE%\MacWinShare\Received`. Absolute paths and `..` in incoming
  archives are neutralised, so a peer cannot write outside that folder.
- Anyone with your pairing code sees everything you copy. Re-pair with
  `.\mws pair --new` if you need to revoke it, then set the new code everywhere.
