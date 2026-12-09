# MacWinShare Fleet — Complete Setup & Usage Guide

Connect any number of **Windows 10/11 PCs**, **Linux workstations**, **other Macs**, and **Android phones** to your main Mac with a **single One-Click setup file** (or one ADB command for Android) and **one-time Administrator approval**.

Once connected, nothing on that device ever asks for repeated UAC prompts, passwords, or `sudo` confirmations again — giving your Mac (and your AI coding agents) direct elevated SSH, interactive desktop-session execution, fast compressed folder sync, live system & process telemetry, and remote **NVIDIA GPU** compute.

---

## 1. True One-Click Setup (No Unzipping, No Terminal Typing)

Run this once on your main Mac — or click **`+ Add Device` → `Build & Reveal 1-Click Files`** inside the **MacWinShare** Mac app (**Displays** / **Fleet & 1-Click** tabs):

```bash
./mws fleet oneclick
```

This writes standalone, double-clickable **single-file installers** directly into `~/MacWinShare/Fleet/`:

| Target OS | Zero-Question One-Way *(Mac → Device)* | Zero-Question Bidirectional *(Mac ↔ Device)* | On-Screen Button Chooser *(1-Click Popup)* |
| :--- | :--- | :--- | :--- |
| **Windows 10 / 11** | `Connect-Windows-OneWay.cmd` | `Connect-Windows-Bidirectional.cmd` | `Connect-Windows-OneClick.cmd` |
| **Another Mac** | `Connect-Mac-OneWay.command` | `Connect-Mac-Bidirectional.command` | `Connect-Mac-OneClick.command` |
| **Linux** | `Connect-Linux-OneWay.sh` | `Connect-Linux-Bidirectional.sh` | `Connect-Linux-OneClick.sh` |
| **Android (Termux)** | `Connect-Android-Termux.sh` *(port 8022 OpenSSH)* | — | Run in Termux, or use `./mws fleet android-enroll` (Wi-Fi ADB) |

### Way A — Copy One File & Double-Click

1. Copy **one** file from `~/MacWinShare/Fleet/` to your target PC (for example, `Connect-Windows-OneWay.cmd` or `Connect-Windows-Bidirectional.cmd` — **no `.zip` to extract!**).
2. Double-click it and click **Yes** once on the Windows Administrator prompt (or enter your `sudo` password once on macOS/Linux).
   - *Tip for Windows SmartScreen:* If Windows displays *"Windows protected your PC"* on a freshly downloaded `.cmd` file, click **More info** → **Run anyway**.
   - If you picked `Connect-Windows-OneClick.cmd` or `Connect-Mac-OneClick.command`, a native GUI dialog lets you click **One-Way** or **Bidirectional** right on screen before elevating.
3. The window configures everything automatically in ~6 seconds, registers with your Mac, and closes itself.

### Way B — 1-Click Browser Download Over Wi-Fi (No USB / File Copy)

If the new machine is on the same Wi-Fi / LAN / Tailscale network:

1. On your main Mac, start the live setup page:
   ```bash
   ./mws fleet enroll
   ```
2. On the new machine, open any web browser to the short URL printed by your Mac:
   ```text
   http://<your-mac-ip>:45795
   ```
3. Click **[Windows 1-Click: One-Way]** or **[Windows 1-Click: Bidirectional]** (or the macOS / Linux button), open the downloaded file, and approve Administrator **once**. Your Mac registers it live within seconds.

### Way C — Offline Install + Auto-Discovery (or Direct SSH Adopt)

- **Installed while your Mac lid was closed?** Run `./mws fleet discover` when you open your Mac — it scans your local subnet, verifies each device's cryptographic enrollment token hash over SSH, and registers every new device automatically.
- **Already have SSH enabled on a machine?** Adopt and configure it remotely in one command without touching that machine:
  ```bash
  ./mws fleet adopt 192.168.1.50 --user alex --name gaming-pc --mode bidirectional
  ```

---

## 2. One-Way vs Bidirectional Control

```text
One-Way Mode (default):
  Main Mac  =======(elevated SSH, desktop, files, GPU)=======>  Remote Device
  Main Mac  <===================(blocked)====================   Remote Device

Bidirectional Mode:
  Main Mac  <======(elevated SSH + `mac` / `ssh mac`)========>  Remote Device
```

- **`one-way`**: Your Mac has full passwordless admin access to the device. The device receives **no** SSH key to your Mac.
- **`bidirectional`**: Your Mac has full access to the device, **and** the device gets its own dedicated SSH key (`~/.ssh/mws_fleet_ed25519`), your Mac's pinned host key, and a `mac` command (`mac` opens a shell on your Mac; `mac info` prints your Mac's live hardware report; `mac <cmd>` runs a command on your Mac).
- **Switch anytime from your Mac** (switching to `one-way` immediately revokes the device's key from your Mac's `~/.ssh/authorized_keys` and deletes the reverse key from the device):
  ```bash
  ./mws fleet mode gaming-pc bidirectional
  ./mws fleet mode gaming-pc one-way
  ```

---

## 3. What the One-Time Admin Setup Configures

Why you never get repeated permission prompts after initial setup:

### On Windows 10 / 11
1. **OpenSSH Server (`sshd`)**: Installs the Windows `OpenSSH.Server` capability (with `winget` fallback), sets startup type to `Automatic`, and starts the service.
2. **PowerShell Policy**: Sets `LocalMachine` execution policy to `RemoteSigned` so `.ps1` scripts executed over SSH never fail with *"running scripts is disabled on this system"*.
3. **Firewall (`MWSFleet-SSH`)**: Opens inbound TCP port `22` strictly to private LANs (`LocalSubnet`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and Tailscale (`100.64.0.0/10`), blocking public internet exposure even on public Wi-Fi profiles.
4. **Elevated SSH Keys**: Adds your Mac's Fleet public key (`~/.macwinshare/fleet/id_ed25519.pub`) to `C:\ProgramData\ssh\administrators_authorized_keys` with strict `SYSTEM` + `Administrators` ACLs — so **every `ssh <device>` session starts directly with an elevated Administrator token (zero UAC prompts)**.
5. **Interactive Desktop Runner (`\MWSFleet\Session`)**: Registers a Scheduled Task (`LogonType Interactive`, `RunLevel Highest`) using headless `conhost.exe --headless` so commands launched via `./mws fleet desktop` or `./mws fleet agy` run **inside the signed-in user's desktop session** (for GUI apps, browsers, Windows Credential Manager, and DirectX/Vulkan/OptiX GPUs) with **zero UAC prompts and zero flashing console windows**.
6. **AC Power**: Disables standby/hibernate timeouts while plugged into AC power so long builds or GPU training runs never drop mid-job.
7. **Fleet Identity**: Writes `C:\ProgramData\MWSFleet\device.json` (storing only `SHA-256(token)`, never the raw enrollment token).

### On Linux & macOS
1. **SSH Server**: Installs and enables `openssh-server` at boot (`apt`, `dnf`, `yum`, `pacman`, `zypper`, `apk`), or turns on macOS Remote Login (`sshd`).
2. **Firewall**: Allows TCP port `22` in `ufw` or `firewalld` when active.
3. **Authorized Key**: Installs your Mac's Fleet public key in `~/.ssh/authorized_keys` (`0700` / `0600`, plus `restorecon` on SELinux systems).
4. **Passwordless Admin (`sudo`)**: Installs `/etc/sudoers.d/mws-fleet` (`<user> ALL=(ALL) NOPASSWD: ALL`), verified via `visudo -cf`, so `./mws fleet run <device> --sudo "..."` never prompts for a password.
5. **Fleet Identity**: Writes `/etc/mws-fleet/device.json`.

### On Android Phones (Cursor, Keyboard, Terminal & SSH)

1. **Mac → Android Cursor & Keyboard Control (Over LAN Wi-Fi, No Root):**
   - Open **MacWin Share** on your phone → **Mac cursor & keyboard** → enable the opt-in **MacWin Share cursor & keyboard** AccessibilityService (kept separate from copy detection so banking apps remain unaffected for clipboard-only users).
   - Drag the phone tile to any edge around **This Mac** in **MacWin Share** (e.g. `Left` for Windows PC AND `Bottom` or `Right` for your Android phone simultaneously — multi-edge routing drives both seamlessly!).
   - Push your Mac pointer off the phone's edge to see the floating macOS pointer on Android: left-click taps/long-presses/drags, right-click goes **Back**, middle-click goes **Home**, two-finger scroll swipes, pinch zooms, and Mac keyboard + `Fn` voice dictation type/paste into focused Android fields.
2. **Android Terminal & Wi-Fi ADB (`./mws fleet android-enroll`):**
   - Connect your phone once over USB or Android **Wireless Debugging**, then run:
     ```bash
     ./mws fleet android-enroll --enable-cursor
     ./mws fleet ssh <phone>               # interactive Android shell from Mac
     ./mws fleet run <phone> "uname -a"    # execute shell command on phone
     ./mws fleet info <phone>              # live Android version, SoC, RAM, storage, battery %, GPU
     ./mws fleet push <phone> ./file.pdf   # push to /sdcard/Download/MWSFleet
     ./mws fleet pull <phone> /sdcard/Download/photo.jpg
     ```
   - Or open **Terminal & SSH** inside the Android **MacWin Share** app for an on-device `/system/bin/sh` shell and a 1-tap **Termux OpenSSH** (`port 8022`) setup command (plus `Connect-Android-Termux.sh` generated by `./mws fleet oneclick`).

---

## 4. Command Reference (`./mws fleet`)

Every enrolled device is automatically written to `~/.macwinshare/fleet/ssh_config` (included at the top of `~/.ssh/config`), so native `ssh`, `scp`, `sftp`, `rsync`, and **VS Code / Cursor / Antigravity Remote-SSH** work directly by device name:

```bash
ssh gaming-pc
scp ./release.zip gaming-pc:
```

### Status & Hardware Telemetry

```bash
./mws fleet list                        # Table of all devices: online state, OS, mode, IP, CPU/RAM/GPU
./mws fleet list --json                 # Machine-readable JSON inventory
./mws fleet info                        # Full live report for all enrolled devices
./mws fleet info gaming-pc              # CPU load bar, RAM, disks, battery, IPs, tools, busiest procs, GPUs
./mws fleet info gaming-pc --watch 2    # Live refreshing dashboard every 2 seconds
./mws fleet local-info                  # Print this Mac's own hardware report
```

### Running Commands, Scripts & Desktop Jobs

```bash
# Run PowerShell (Windows) or sh (Linux/macOS) with clean UTF-8 output and exit codes
./mws fleet run gaming-pc "git --version; python --version"
./mws fleet run all "hostname"                              # Parallel execution across every device
./mws fleet run pc1,pc2 "whoami"                            # Parallel execution on selected devices
./mws fleet run ubuntu-box --sudo "systemctl restart nginx" # Passwordless sudo on Linux/macOS
./mws fleet run gaming-pc --script ./build.ps1 -C 'C:\Work' # Upload & run a local script file

# Run inside the signed-in user's desktop session (GUI windows, Credential Manager, WDDM GPU)
./mws fleet desktop gaming-pc "notepad.exe" --no-wait
./mws fleet desktop gaming-pc -C 'C:\Work\App' "npm run tauri build"

# Run headless Antigravity (`agy -p`) inside the device's signed-in session (returns JSON)
./mws fleet agy gaming-pc -C 'C:\Users\alex\Projects\MyApp' "Run tests and fix failures"
```

### Fast Compressed Folder & File Sync

Streams `tar.gz` directly over multiplexed SSH (automatically skipping `node_modules`, `.venv`, `venv`, `__pycache__`, `.DS_Store`, `.gradle`, `.next`, and `target` unless `--all` is passed):

```bash
# Push Mac files/folders to a device (defaults to ~/MWSFleet if --dest is omitted)
./mws fleet push gaming-pc ./MyProject --dest 'C:\Work'
./mws fleet push gaming-pc ./dist --dest 'C:\Work\MyProject' --all

# Pull remote files/folders back to your Mac
./mws fleet pull gaming-pc 'C:\Work\MyProject\build' --dest ./downloads

# Read lines from a remote file without downloading it
./mws fleet cat gaming-pc 'C:\Work\MyProject\package.json' --start 1 --lines 80
```

### Port Tunneling to Localhost

Forward remote services (Ollama `11434`, ComfyUI `8188`, vLLM `8000`, Jupyter `8888`, web apps) straight to `127.0.0.1` on your Mac:

```bash
./mws fleet tunnel gaming-pc 11434 8188:8188
```

---

## 5. Remote NVIDIA GPU Compute

Whenever an enrolled Windows or Linux machine has an NVIDIA GPU (`nvidia-smi`), Fleet automatically surfaces its driver version, CUDA version, VRAM total/used/free, utilization %, temperature, power draw, and active GPU compute processes.

```bash
# Live NVIDIA GPU status across all online devices (highlights best available GPU)
./mws fleet gpu
./mws fleet gpu --watch 2
```

### Offloading Jobs with `gpu-run`

`./mws fleet gpu-run` automatically queries every online device, picks the NVIDIA GPU with the **most free VRAM** (preferring GPUs under 80% utilization), prepends CUDA Toolkit `bin` + `NVSMI` to `PATH`, sets `CUDA_VISIBLE_DEVICES`, and streams live output:

```bash
# Auto-pick the best NVIDIA GPU across your fleet
./mws fleet gpu-run "python -c 'import torch; print(torch.cuda.get_device_name(0))'"

# Full workflow: push Mac folder -> run on remote NVIDIA GPU -> pull outputs back to Mac
./mws fleet gpu-run \
  --push ./render_project \
  --pull 'MWSFleet\render_project\output' \
  --pull-dest ./rendered_frames \
  "python render.py --samples 512"

# Run a local Python/PowerShell/shell script on a specific device & GPU index
./mws fleet gpu-run --device gaming-pc --gpu 0 --script ./benchmark_cuda.py

# Add --desktop for DirectX / Vulkan / OptiX / Blender Eevee jobs that require Windows Session 1
./mws fleet gpu-run --device gaming-pc --desktop "blender -b scene.blend -E CYCLES -f 1 -- --cycles-device OPTIX"
```

---

## 6. AI Agent Integration (Built-in MCP Server)

MacWinShare Fleet ships with a zero-dependency stdio **Model Context Protocol (MCP)** server (`./mws fleet mcp`) so Antigravity, Claude Code, Codex, Gemini CLI, and Cursor can use every enrolled machine and NVIDIA GPU directly.

Print the ready-to-paste MCP configuration snippet:

```bash
./mws fleet mcp --print-config
```

| MCP Tool | Description |
| :--- | :--- |
| `fleet_list_devices` | List all enrolled devices, live reachability, IP, control mode, and CPU/GPU summary |
| `fleet_device_info` | Live CPU, RAM, disk, battery, network, tool, top-process, and NVIDIA GPU report |
| `fleet_gpu_status` | Live NVIDIA GPU VRAM/utilization across all devices + recommended GPU |
| `fleet_run` | Execute an elevated PowerShell / shell command (`cwd`, `sudo`, `timeout`) |
| `fleet_desktop_run` | Execute a command inside the signed-in interactive desktop session |
| `fleet_gpu_run` | Auto-select best NVIDIA GPU, optionally push inputs, run CUDA job, and pull outputs |
| `fleet_push_files` | Compress and stream local Mac folders/files to a device |
| `fleet_pull_files` | Compress and stream remote folders/files back to this Mac |
| `fleet_read_file` | Read line ranges from a text file on a device |
| `fleet_set_mode` | Switch a device between `one-way` and `bidirectional` control |
| `fleet_build_package` | Build fresh setup packages for enrolling additional devices |

---

## 7. Wake-on-LAN, Repair, Security & Removal

```bash
./mws fleet wake gaming-pc              # Wake a sleeping PC via Wake-on-LAN magic packets
./mws fleet setup gaming-pc             # Re-apply firewall, desktop runner, and key setup over SSH
./mws fleet tokens                      # View active enrollment tokens
./mws fleet tokens --revoke-all         # Revoke old installer tokens (already-enrolled devices stay connected)
./mws fleet forget gaming-pc            # Remove device from this Mac (and revoke any bidirectional key)
./mws fleet forget gaming-pc --wipe     # Also remove Mac's key, scheduled task, firewall & sudoers on the device
```

### Security Architecture

- **Isolated Fleet Key**: Stored at `~/.macwinshare/fleet/id_ed25519` (`0600`), separate from your personal/GitHub SSH keys, with `IdentitiesOnly yes` and `ForwardAgent no` so remote machines can never access your Mac's SSH agent.
- **DHCP-Resilient Pinned Host Keys**: Each device's `ed25519` host key is pinned at enrollment under a stable `HostKeyAlias` (`mwsfleet-<id>`) with `StrictHostKeyChecking yes`. When a router assigns a new IP, Fleet automatically locates the device via MacWinShare's `status.json`, ARP MAC cache, `.local` mDNS, or subnet host-key verification without weakening host-key checks.
- **LAN-Scoped Enrollment & Verified Callbacks**: The HTTP enrollment server rejects non-LAN/Tailscale IPs, hashes tokens on disk (`SHA-256`), pins script `SHA-256` digests in terminal one-liners, and verifies `device.json` over authenticated outbound SSH before authorizing any `bidirectional` key on your Mac.
