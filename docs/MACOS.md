# MacWinShare on macOS

Complete setup for a Mac, from nothing installed to copying and pasting with your
Windows PC.

---

## The short version

From the `MacWinShare` folder, in Terminal:

```bash
chmod +x install/install_macos.sh
./install/install_macos.sh
./mws pair "PASTE-THE-CODE-FROM-THE-OTHER-MACHINE"
./mws stop && ./mws start
./mws peers
```

Click **Allow** if macOS asks about incoming connections.

---

## 1. Check Python

macOS ships with a usable `python3`. Check it:

```bash
python3 --version
```

Anything 3.8 or newer is fine. If it is missing or too old, install a current one:

```bash
brew install python3
```

or download from <https://www.python.org/downloads/>.

## 2. Run the installer

From the `MacWinShare` folder:

```bash
chmod +x install/install_macos.sh
./install/install_macos.sh
```

It will:

- find a suitable Python
- create a virtualenv in `.venv` and install `cryptography`, `Pillow` and `PyObjC`
- create the `./mws` wrapper
- run the diagnostics
- register the app to start at login
- print this machine's **pairing code**

Options:

| Flag | Effect |
| --- | --- |
| `--no-autostart` | Install everything but do not start at login. |
| `--pair CODE` | Set the pairing code as part of the install. |

### Why a virtualenv

Homebrew and recent python.org builds are marked *externally managed* (PEP 668)
and refuse `pip install` into their own site-packages. Rather than override that
with `--break-system-packages`, which can damage a Homebrew installation, the
installer creates `.venv` and installs there. That also pins the exact interpreter
the login agent runs.

The consequence: **use `./mws` rather than `python3 run.py`.** The wrapper selects
the virtualenv interpreter. Calling `python3` directly may pick up an interpreter
without PyObjC, which silently degrades the clipboard to text only.

```bash
./mws status          # do this
python3 run.py status # not this
```

### PyObjC and why it matters

On macOS, text works with nothing extra, but **images and files need PyObjC**. If
it is missing, `./mws doctor` reports the backend as `macos-textonly`. To fix:

```bash
.venv/bin/python -m pip install pyobjc-framework-Cocoa
./mws stop && ./mws start
```

## 3. Pair with the other machine

Both machines must hold the same pairing code. It is the encryption key: a machine
with a different code cannot decrypt anything, so the two silently ignore each
other.

Show this Mac's code:

```bash
./mws pair
```

Or set the code from another machine:

```bash
./mws pair "ABCDE-FGHIJ-KLMNP-QRSTU"
./mws stop && ./mws start
```

Use the code the other machine printed, not the example above.

Then confirm both machines print the **same fingerprint**:

```bash
./mws status
```

## 4. The firewall

macOS only prompts when its application firewall is enabled. If it is, click
**Allow incoming connections** the first time the daemon starts.

Check the current state:

```bash
/usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate
```

If it is disabled, nothing blocks MacWinShare and there is no prompt to expect.

The daemon needs **TCP 45789** inbound for transfers and **UDP 45788** for
discovery.

## 5. Confirm the bridge

```bash
./mws peers
```

Reach for this whenever syncing is not working. It separates the three failures
that otherwise look identical:

- **Nothing heard** — the other daemon is not running, the machines are on
  different networks, or a firewall is dropping traffic.
- **Heard but undecryptable** — the other machine is there, but the pairing codes
  differ.
- **Heard and decrypted, TCP unreachable** — discovery works; a firewall is
  blocking port 45789.

## Do I need to keep Terminal open?

**No.** One background process runs per machine, and nothing needs to stay open.

The nuance: `./mws start` runs the daemon **in the foreground** — it prints
"Ctrl+C to stop" and holds that window. Close the window and it dies. That mode is
for watching the log live while debugging.

For normal use, launchd owns the daemon. The installer registered it, so it is
already running detached — it has no controlling terminal and its parent is
`launchd`, not your shell:

```bash
ps -o pid,ppid,tty -p $(cat ~/.macwinshare/macwinshare.pid)
```

`PPID 1` and a `??` terminal confirm it is fully independent. Close every Terminal
window and it keeps running; `KeepAlive` also restarts it if it ever exits.

Check on it any time from a fresh window:

```bash
./mws status
```

## 6. Use it

Nothing to launch. Copy on either machine, paste on the other. Incoming files also
land in `~/MacWinShare/Received`, so a failed clipboard hand-off never loses the
transfer.

---

## Controlling the Windows PC from this Mac

Optional, and off by default. Turn it on and pushing the pointer into the **left
edge** of the Mac's screen hands it to the Windows machine: the pointer appears at
the right-hand edge of the PC's screen, and the Mac's keyboard and trackpad drive
it until you push back off the left edge of the PC's screen.

This is a software KVM. It forwards input only — it does not show you the PC's
screen, so you need to be able to see the monitor.

### Turn it on

```bash
./mws config --set input_share_enabled=true
./mws stop && ./mws start
```

Nothing to configure on the PC: it accepts remote control by default.

### Grant the two macOS permissions

Capturing input needs **Accessibility** and **Input Monitoring**. macOS offers no
API to grant these — only prompts you answer yourself. Ask for them with:

```bash
./mws permissions
```

Allow whatever dialogs appear, then restart the daemon:

```bash
./mws stop && ./mws start
```

Confirm it worked. This line is the one that matters:

```bash
./mws log -n 20 | grep "input sharing"
# input sharing armed - push the pointer into the left edge to cross
```

#### Why the command bothers going through the app bundle

macOS attributes a permission to the **application that asked for it**. Ask from
your terminal and you have granted your terminal, which does nothing for the
daemon that runs at login. So `mws permissions` re-runs itself through
`~/Applications/MacWinShare.app` and asks from there.

For that to be possible, the bundle's executable has to be something macOS can
attribute a grant to — a real binary, not a script. `autostart install` builds it
by copying the actual interpreter out of Python's framework and pointing it at
this project's virtualenv with a `pyvenv.cfg`. The upshot is that the daemon runs
*as* MacWinShare rather than as Python, which is also why the login item is named
properly and carries the app icon.

You can see that for yourself:

```bash
ps -p "$(cat ~/.macwinshare/macwinshare.pid)" -o comm=
# ~/Applications/MacWinShare.app/Contents/MacOS/MacWinShare
```

If that printed something ending in `Python.app/Contents/MacOS/Python`, the
bundle was built the fallback way and cannot hold the grant — run
`./mws autostart install` again.

#### If the prompt never appears

macOS only asks once per application and remembers the answer, including a denial.
Remove **MacWinShare** from both lists in System Settings → Privacy & Security,
then run `./mws permissions` again. Adding
`~/Applications/MacWinShare.app` by hand with the **+** button works too.

Note that `./mws doctor` reports the permissions of the process running *that
command*, usually inherited from your terminal — so it can say yes while the
daemon says no. The log is the honest answer.

Nothing here can break the clipboard: if input sharing cannot start, it logs the
reason and the rest of MacWinShare carries on.

### Using it

Think of the PC's monitor as sitting immediately to the **left** of your Mac,
because that is the edge you push through to reach it.

#### Crossing takes two movements, on purpose

Sliding the pointer into the edge **does not** cross. It stops there. To go over,
let go — or just pause — and then push into the edge again:

1. Move the pointer to the left edge. It parks.
2. Lift your finger off the trackpad, or simply stop moving for a moment.
3. Push left again. Now it crosses.

The reason is that the left edge is also where you reach for the Apple menu, the
Dock, and the close button of a maximised window. If one continuous sweep could
cross, every one of those would risk throwing your pointer onto the other machine
mid-task. Requiring a second, separate push makes crossing something you can only
do deliberately.

**Coming back works exactly the same way**, from the right edge of the Windows
screen — the side facing your Mac. Slide into it, pause, push again. You never
have to cross the whole PC screen to get home; Windows' left edge is the far side
and the pointer simply stops there.

#### The rest of the behaviour

- **The Mac's pointer stays put** while the PC has control: hidden and pinned, so
  it cannot follow your hand around behind the scenes.
- **Corners never cross at all.** The top 80px and bottom 80px of the edge are
  excluded, so even a deliberate double push there does nothing. Adjust with
  `./mws config --set input_corner_margin=120`, or `0` to make the whole edge live.
- **A pause counts as letting go.** macOS sends no movement events while the
  pointer is still, so holding it against the edge for a moment is the same as
  lifting your finger.

Three settings control the feel:

```bash
./mws config --set input_edge_push=25       # harder shove needed to cross
./mws config --set input_corner_margin=120  # bigger dead zone at top and bottom
./mws config --set input_gesture_gap=0.25   # longer pause required between the
                                            # two movements
```

Set `input_gesture_gap=0` to go back to crossing in a single sweep.

If crossing into Windows feels hesitant, reduce the extra edge push on the Mac:

```bash
./mws config --set input_edge_push=6
./mws stop && ./mws start
```

The default is `14` to prevent accidental crossings; `6` retains a small guard
while making the initial handoff feel quicker.

#### Keyboard: keep using Mac shortcuts

On by default. Your MacBook keyboard keeps working the way your hands expect, and
the shortcuts are translated on the way over.

Two groups, worth understanding because they work for different reasons.

**Already correct, no translation involved.** Command is mapped onto Control, so
these differ only by modifier:

| Mac | Windows |
| --- | --- |
| ⌘C ⌘V ⌘X | Ctrl+C, Ctrl+V, Ctrl+X |
| ⌘Z ⌘A ⌘S | Ctrl+Z, Ctrl+A, Ctrl+S |
| ⌘F ⌘N ⌘W ⌘T | Ctrl+F, Ctrl+N, Ctrl+W, Ctrl+T |

**Translated,** because Windows uses a different key entirely:

| Mac | Windows | What it does |
| --- | --- | --- |
| ⌘← / ⌘→ | Home / End | Start and end of line |
| ⌘↑ / ⌘↓ | Ctrl+Home / Ctrl+End | Start and end of document |
| ⌥← / ⌥→ | Ctrl+← / Ctrl+→ | Move by word |
| ⌥⌫ | Ctrl+Backspace | Delete previous word |
| ⌘Tab | Alt+Tab | Switch application |
| ⌘Q | Alt+F4 | Quit application |
| ⌃V (Control+V) | Win+V | Open Windows Clipboard History |

<kbd>Shift</kbd> passes through all of them, so ⌘⇧← selects to the start of the
line and ⌘⇧Tab cycles applications backwards.

⌥← is the one that matters most: untranslated it arrives as Alt+←, which navigates
**back a page** in any browser. Trying to move the caret one word would lose what
you were reading.

Turn it off if you would rather use real Windows shortcuts:

```bash
./mws config --set input_normalise_keys=false
./mws stop && ./mws start
```

The setting only exists on the Mac. It is sent to the PC on every crossing, so
there is nothing to configure or restart over there.

The Mac's own Control key stays available as a plain Control: it maps to the other
side of Windows Control, so Control+← reaches Windows unchanged while ⌘← becomes
Home. The one deliberate exception is <kbd>⌃V</kbd>: because <kbd>⌘V</kbd> already
pastes as <kbd>Ctrl+V</kbd>, pressing <kbd>Control</kbd>+<kbd>V</kbd> on the Mac
translates to <kbd>Win+V</kbd> to open Windows Clipboard History (the PC's own
physical keyboard continues to treat <kbd>Ctrl+V</kbd> as paste).

#### Voice dictation (<kbd>Fn</kbd> — Wispr Flow & macOS Dictation)

Works out of the box while controlling Windows, using your Mac's microphone and
local dictation app (such as **Wispr Flow** or macOS Dictation):

- **Hold-to-talk (long-press <kbd>Fn</kbd>):** Hold <kbd>Fn</kbd>, speak, and
  release <kbd>Fn</kbd>.
- **Hands-free lock (double-press <kbd>Fn</kbd>):** Double-tap <kbd>Fn</kbd> to
  latch recording, speak for as long as you need, then tap <kbd>Fn</kbd> once to
  finish.
- **Hardware <kbd>Fn</kbd> combinations keep working:** Pressing another key while
  holding <kbd>Fn</kbd> (for example <kbd>Fn</kbd>+<kbd>⌫</kbd> for Forward Delete
  or <kbd>Fn</kbd>+arrows) immediately cancels dictation capture and forwards the
  key normally to Windows.

Under the hood, `MacController` passes <kbd>Fn</kbd> (`0x3F`) through to macOS,
raises an imperceptible AppKit focus shield (`MacDictationSink`) so your dictation
tool never pastes into an open Mac window behind the scenes, swallows any synthetic
<kbd>⌘V</kbd> from the dictation helper, and writes the encrypted `CLIP` payload
plus `INPUT(paste)` in a single atomic socket send so Windows always updates its
clipboard before pressing <kbd>Ctrl+V</kbd>. When the dictation tool restores your
previous Mac clipboard ~150 ms later, that restore is automatically ignored so the
new transcript stays on Windows.

#### Scroll speed

Windows scrolls in whole wheel notches — one click, three lines by default — and
has no notion of a partial one. A trackpad has no notches at all: it reports a
stream of small pixel movements, dozens per second. Those movements are therefore
accumulated and turned into notches once enough travel has built up, roughly one
notch per 48px of finger travel.

```bash
./mws config --set input_scroll_speed=0.6      # slower
./mws stop && ./mws start
```

Lower is slower. A real mouse wheel is unaffected at any setting of `1.0`: one
click stays one notch, because a wheel already has notches to pass through.

#### Pinch to zoom

Works. Windows has no pinch gesture — it zooms with Ctrl and the scroll wheel — so
a pinch is converted into whole zoom steps and sent as Ctrl+wheel. Browsers,
editors, Explorer and Office all respond. Unlike mouse, keyboard, and scrolling,
macOS only allows an app to observe a pinch globally, not cancel it, so the app
visible on the Mac may also receive the pinch.

```bash
./mws config --set input_zoom_speed=0.7      # slower
./mws stop && ./mws start
```

A comfortable pinch gives about four steps. Two-finger double tap sends three in
one go.

Other gestures — rotate, three- and four-finger swipes, Mission Control,
Launchpad — are **not** forwarded. There is nothing on Windows to translate them
to. While the PC has control they are swallowed rather than passed through, since
otherwise a gesture aimed at the other machine would rearrange your Mac behind
your back.

#### Pointer speed on the other screen

Movement is one-to-one by default, which feels sluggish whenever the PC's screen
is larger than the Mac's — covering a 1920px screen from a 1470px one needs about a
third more hand travel for the same visual distance.

```bash
./mws config --set input_pointer_speed=1.6
./mws stop && ./mws start
```

Roughly `remote width ÷ local width` makes the two screens feel the same; go higher
for a snappier pointer. Values are clamped to 0.1–10, because a typo here leaves
the pointer unusable on a machine you would then have to walk over to.

Worth knowing: **the PC's own mouse speed and acceleration settings cannot fix
this.** Positions are sent as absolute coordinates, and those settings only affect
relative motion, so Windows never sees a movement to accelerate. This setting is
the only dial. Display scaling ("DPI") is unrelated — it changes how large things
are drawn, not how far the pointer travels.
- **Shortcuts:** <kbd>⌘</kbd> arrives as <kbd>Ctrl</kbd>, so ⌘C and ⌘V behave the
  way you expect on Windows. The Mac's own Control key also acts as Ctrl. Option
  becomes Alt.
- While the PC has control the Mac's pointer is hidden and stays put, and your
  keystrokes do not reach Mac apps.

If the link drops mid-session, control returns to the Mac automatically rather
than leaving you with a dead pointer.

### The PC needs updating too

The half that replays the input lives on the Windows machine, and older versions
do not have it — they ignore the input messages without complaint, so the
clipboard still works and nothing looks wrong while nothing happens.

Confirm the PC is on a version that supports it:

```bash
./mws log -n 30 | grep "remote screen"
# remote screen is 2560x1440
```

A machine that reports its screen size is one that can be driven. If that line
never appears, update the PC (`git pull`, then stop and start the daemon there) —
see [the Windows guide](WINDOWS.md#being-controlled-from-the-mac). Until then the
Mac assumes 1920×1080 and the pointer will land in the wrong place on any other
resolution.

### What cannot work

These are properties of the two operating systems, not gaps in the code:

- **UAC prompts, the Windows lock screen, and Ctrl+Alt+Del** run on a separate
  privileged desktop that rejects injected input. That restriction is what stops
  malware from approving its own elevation prompt.
- **Windows apps running as administrator** ignore forwarded input unless the
  daemon on the PC is also elevated.
- **macOS password fields** often enable secure input, which suspends event taps.
  Typing into one may not forward.

### Turn it off

```bash
./mws config --set input_share_enabled=false
./mws stop && ./mws start
```

To refuse being controlled by anyone, on either machine:

```bash
./mws config --set input_accept=false
```

## Everyday commands

```bash
./mws status          # running? paired? recent transfers?
./mws peers           # which other machines can this Mac see?
./mws log -n 40       # what just happened
./mws stop            # stop the daemon
./mws start           # start it again
./mws doctor          # check this machine's setup
./mws permissions     # grant macOS the access input sharing needs
```

Send something without touching the clipboard:

```bash
./mws send ~/Desktop/report.pdf ~/Desktop/photos
./mws send --text "just this string"
./mws send                                  # send the current clipboard
```

## Start at login

The installer sets this up with a launchd agent that has `KeepAlive`, so the
daemon is restarted if it ever exits.

```bash
./mws autostart status
./mws autostart install
./mws autostart uninstall
```

### Why it appears as "MacWinShare" and not "python"

macOS attributes background items to an application. A launch agent pointed
straight at an interpreter gets announced as *"python can run in the background"*,
which is unhelpful and slightly alarming.

Renaming the interpreter does not fix it: framework builds of Python re-exec
themselves into `Python.app`, so the running process image is always Python. So
`autostart install` generates a small application bundle at
`~/Applications/MacWinShare.app` and names it in the agent's
`AssociatedBundleIdentifiers` key, which is what macOS reads when deciding what to
call a background item. The bundle is marked `LSUIElement`, so there is no Dock
icon and no menu bar item.

You can see the entry in **System Settings → General → Login Items & Extensions**.
macOS caches that list, so an older install may still show a stale `python` entry
until you log out or toggle it.

If you ever see the old notification again, re-run:

```bash
./mws autostart install
```

`autostart uninstall` removes both the agent and the generated bundle.

## Where things live

| What | Path |
| --- | --- |
| Settings and pairing code | `~/.macwinshare/config.json` |
| Log | `~/.macwinshare/macwinshare.log` |
| launchd output | `~/.macwinshare/launchd.out.log`, `launchd.err.log` |
| Received files | `~/MacWinShare/Received` |
| Login agent | `~/Library/LaunchAgents/com.macwinshare.agent.plist` |
| Generated app bundle | `~/Applications/MacWinShare.app` |

`config.json` contains the pairing code in plain text. Treat it like a password.

## Settings

```bash
./mws config                              # show everything
./mws config --set device_name="Work Mac"
./mws config --set sync_images=false
./mws config --set max_payload_mb=512
```

| Setting | Default | Notes |
| --- | --- | --- |
| `sync_text`, `sync_images`, `sync_files` | `true` | Turn off a category entirely. |
| `send_enabled`, `receive_enabled` | `true` | Make this machine one-way. |
| `max_payload_mb` | `128` | Anything larger is refused and logged. |
| `tcp_port`, `udp_port` | `45789`, `45788` | Change on **every** machine if something else owns the port. |
| `peers` | `[]` | e.g. `192.168.1.42` — for networks where broadcast is blocked. |
| `poll_interval` | `0.25` | Seconds between clipboard checks. A cheap counter read on macOS. |

Changes take effect after `./mws stop` then `./mws start`.

---

## Troubleshooting

**`externally-managed-environment` from pip.**
Expected on Homebrew and recent python.org builds. Use the virtualenv the
installer creates rather than fighting it: `.venv/bin/python -m pip install ...`.

**Text syncs, images and files do not.**
PyObjC is missing. `./mws doctor` will show the backend as `macos-textonly`.
Install it into the virtualenv and restart, as above.

**The two machines never find each other.**
Run `./mws peers` and follow what it reports. Check the machines are on the same
subnet, then the firewalls. Guest and corporate Wi-Fi very often block
device-to-device traffic entirely — look for "client isolation" or "AP isolation".
A phone hotspot is the fastest way to rule that out.

**Fingerprints do not match.**
The pairing codes differ. Re-run `./mws pair "<CODE>"` with the exact code from
the other machine, then stop and start.

**The pointer will not cross to the PC.**
Crossing needs two separate movements: slide into the edge, pause or lift your
finger, then push again. A single sweep parks at the edge by design. If the pause
feels fussy, `./mws config --set input_gesture_gap=0.1`, or `0` to cross in one
sweep. Also check you are not in the top or bottom 80px of the edge, which never
cross.

**The pointer crosses when I did not mean it to.**
Raise the shove needed, the dead zone, or the pause:
`input_edge_push`, `input_corner_margin`, `input_gesture_gap`.

**`autostart install` says it worked but the daemon is not running.**
Check it is really registered:

```bash
launchctl list | grep macwinshare
```

`launchctl` reports some failures as success, so `autostart install` now verifies
registration itself and raises an error if it did not take. If you see nothing
here, look at `~/.macwinshare/launchd.err.log`.

**Nothing in the log at all.**
The daemon is not running. `./mws status`, then `./mws start` without `--quiet` and
read the output.

## Uninstall

```bash
./mws stop
./mws autostart uninstall
```

That also removes `~/Applications/MacWinShare.app`. Then delete the project folder,
plus these if you want it fully gone:

- `~/.macwinshare` (settings and log)
- `~/MacWinShare` (received files)

## Security notes

- Everything on the wire is encrypted with AES-256-GCM, keyed from the pairing
  code. Payloads that fail to decrypt are dropped without being parsed.
- The daemon accepts connections from anyone holding the pairing code. On an
  untrusted network, restrict it:
  `./mws config --set allow_networks=192.168.1.0/24`.
- Received files are written with sanitised names inside `~/MacWinShare/Received`.
  Absolute paths and `..` in incoming archives are neutralised, so a peer cannot
  write outside that folder.
- Anyone with your pairing code sees everything you copy. Re-pair with
  `./mws pair --new` if you need to revoke it, then set the new code everywhere.
