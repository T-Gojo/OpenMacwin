#!/usr/bin/env python3
"""Unit and local integration tests for MacWinShare Fleet (`macwinshare.fleet`).

Runs completely isolated under a temporary MACWINSHARE_HOME and temporary HOME
so it never touches the user's real ~/.macwinshare or ~/.ssh.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from macwinshare.fleet import DEVICE_DIR, enroll, info, mcp_server, ops, sshx, store  # noqa: E402


class IsolatedHomeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mws-fleet-test-"))
        self.fake_home = self.tmp / "home"
        self.mws_home = self.tmp / "mws_home"
        self.fake_home.mkdir()
        self.mws_home.mkdir()
        self._env = mock.patch.dict(
            os.environ,
            {"HOME": str(self.fake_home), "MACWINSHARE_HOME": str(self.mws_home)},
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestStoreAndSSHConfig(IsolatedHomeTestCase):
    def test_clean_name(self) -> None:
        self.assertEqual(store.clean_name("  Gaming PC #1! "), "gaming-pc-1")
        self.assertEqual(store.clean_name("WORKSTATION-PC"), "workstation-pc")
        with self.assertRaises(ValueError):
            store.clean_name("---")

    def test_ssh_option_and_config_injection_rejected(self) -> None:
        for bad_host in ["-oProxyCommand=calc", "192.168.1.2\n  ProxyCommand calc", "host;rm", ""]:
            with self.assertRaises(ValueError):
                store.validate_host(bad_host)
            self.assertEqual(sshx.keyscan(bad_host), "")
        for bad_user in ["-oProxyCommand=calc", "user\n  ProxyCommand calc", "user name", ""]:
            with self.assertRaises(ValueError):
                store.validate_user(bad_user)
        for bad_id in ["id' && calc", "id\nfoo", "../etc", ""]:
            with self.assertRaises(ValueError):
                store.validate_id(bad_id)

    def test_registry_key_known_hosts_and_ssh_config(self) -> None:
        pub = store.ensure_key()
        self.assertTrue(pub.startswith("ssh-ed25519 "))
        self.assertEqual(stat.S_IMODE(store.key_path().stat().st_mode), 0o600)

        reg = store.Registry()
        dev = store.Device(
            name="rtx-box",
            id="a1b2c3d4e5f6",
            os="windows",
            user="alex",
            host="192.168.1.200",
            hostname="RTX-BOX",
            addresses=["192.168.1.200"],
            macs=["AA:BB:CC:DD:EE:FF"],
            mode="bidirectional",
            admin=True,
            host_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHostKey comment",
        )
        reg.devices[dev.name] = dev
        tok = "secret_enroll_token_123"
        reg.pending[tok] = {
            "device_id": "auto",
            "name": "auto",
            "mode": "ask",
            "reusable": True,
            "expires": 9999999999,
        }
        reg.pending["expired_tok"] = {"device_id": "old", "expires": 1}
        reg.save()

        # Reload drops expired tokens and keeps active ones
        loaded = store.Registry.load()
        self.assertIn("rtx-box", loaded.devices)
        self.assertNotIn("expired_tok", loaded.pending)
        self.assertIsNotNone(loaded.pending_for_device(token=tok))
        tok_hash = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        self.assertEqual(loaded.pending_for_device(token_hash=tok_hash)[0], tok)
        self.assertIsNone(loaded.pending_for_device(token_hash="0" * 64))

        # Lookup by hostname or id works
        self.assertEqual(loaded.get("RTX-BOX").name, "rtx-box")
        self.assertEqual(loaded.get("a1b2c3d4e5f6").name, "rtx-box")

        # known_hosts & ssh_config security flags
        kh = store.known_hosts_path().read_text()
        self.assertIn("mwsfleet-a1b2c3d4e5f6 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHostKey", kh)
        scfg = store.ssh_config_path().read_text()
        self.assertIn("Host rtx-box mwsfleet-rtx-box", scfg)
        self.assertIn("ForwardAgent no", scfg)
        self.assertIn("StrictHostKeyChecking yes", scfg)

        # ~/.ssh/config Include is idempotent
        self.assertTrue(store.install_ssh_include())
        self.assertFalse(store.install_ssh_include())
        user_ssh = (self.fake_home / ".ssh" / "config").read_text()
        self.assertEqual(user_ssh.count("Include "), 1)


class TestSSHHelpersAndInfo(IsolatedHomeTestCase):
    def test_clixml_stderr_cleaning(self) -> None:
        raw = (
            '#< CLIXML\r\n'
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="0"><MS><AV>Preparing modules</AV></MS></Obj>'
            '<S S="Error">Cannot find path &apos;C:\\missing&apos;_x000D__x000A_</S>'
            '</Objs>'
        )
        cleaned = sshx.clean_stderr(raw)
        self.assertEqual(cleaned.strip(), "Cannot find path 'C:\\missing'")

    def test_unix_report_with_nvidia_gpu(self) -> None:
        sample = "\n".join([
            "os\tfamily\tlinux",
            "os\tname\tUbuntu 24.04 LTS",
            "os\tarch\tx86_64",
            "host\thostname\trender-node",
            "host\tuser\talex",
            "host\tuptime_s\t7200",
            "cpu\tname\tAMD Ryzen 9 7950X",
            "cpu\tcores\t16",
            "cpu\tthreads\t32",
            "cpu\tload_pct\t15",
            "mem\ttotal_mb\t65536",
            "mem\tused_mb\t16384",
            "disk\t/\text4\t1000.0\t720.5",
            "nv\tsmi\t/usr/bin/nvidia-smi",
            "nv\tcuda\t12.6",
            "nvgpu\t0\tNVIDIA GeForce RTX 4090\tGPU-1234\t560.35.03\t24564\t2048\t12\t46\t85.5\t450.0",
            "nvproc\tGPU-1234\t4321\tpython3\t1536",
            "tool\tpython\tPython 3.12.4",
        ])
        rep = info.parse_unix_report(sample)
        self.assertEqual(rep["nvidia"]["cuda"], "12.6")
        self.assertEqual(len(rep["nvidia"]["gpus"]), 1)
        self.assertEqual(rep["nvidia"]["gpus"][0]["name"], "NVIDIA GeForce RTX 4090")
        self.assertEqual(rep["nvidia"]["procs"][0]["mem_mb"], 1536)

        summary = info.summarize(rep)
        self.assertTrue(summary["nvidia"])
        self.assertEqual(summary["gpus"], ["NVIDIA GeForce RTX 4090"])

        rendered = info.format_report("render-node", rep)
        self.assertIn("NVIDIA GeForce RTX 4090", rendered)
        self.assertIn("CUDA 12.6", rendered)
        self.assertIn("python3 uses 1536 MB", rendered)


class TestOpsSecurityAndGPU(IsolatedHomeTestCase):
    def test_windows_tar_path_injection_blocked(self) -> None:
        for bad in ['C:\\foo" && calc.exe', "C:\\foo&whoami", "C:\\a|b", "C:\\a\nb", "C:\\a%PATH%"]:
            with self.assertRaises(ops.FleetError):
                ops._check_win_tar_path(bad)
        # Normal Windows paths pass cleanly
        ops._check_win_tar_path(r"C:\Users\alex\Desktop\Workspace\My Project (1)")

    def test_gpu_picker_and_command_wrapper(self) -> None:
        gpus = [
            {"device": "busy-box", "index": 0, "name": "RTX 4090", "mem_total_mb": 24576, "mem_used_mb": 1000, "util_pct": 95},
            {"device": "idle-box", "index": 1, "name": "RTX 4080", "mem_total_mb": 16384, "mem_used_mb": 1024, "util_pct": 5},
            {"device": "small-box", "index": 0, "name": "RTX 3060", "mem_total_mb": 12288, "mem_used_mb": 2048, "util_pct": 0},
        ]
        best = ops.pick_gpu(gpus)
        self.assertEqual(best["device"], "idle-box")
        self.assertEqual(best["index"], 1)

        win_dev = store.Device(name="win", id="1111", os="windows", user="u")
        win_cmd = ops.prepare_gpu_command(win_dev, "python train.py", 1, cwd=r"C:\work")
        self.assertIn("$env:CUDA_VISIBLE_DEVICES='1'", win_cmd)
        self.assertIn("Set-Location -LiteralPath 'C:\\work'", win_cmd)

        lin_dev = store.Device(name="lin", id="2222", os="linux", user="u")
        lin_cmd = ops.prepare_gpu_command(lin_dev, "python3 train.py", 0, cwd="/tmp/work")
        self.assertIn("export CUDA_VISIBLE_DEVICES='0'", lin_cmd)
        self.assertIn("cd '/tmp/work'", lin_cmd)

    def test_mac_authorize_and_unauthorize_preserves_other_keys(self) -> None:
        ak = self.fake_home / ".ssh" / "authorized_keys"
        ak.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ak.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExistingKey user@laptop\n")

        dev = store.Device(name="pc2", id="deadbeef1234", os="windows", user="alex")
        ops.mac_authorize(dev, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDeviceKey pc2")
        content = ak.read_text()
        self.assertIn("ExistingKey", content)
        self.assertIn("mws-fleet-device:deadbeef1234", content)

        self.assertTrue(ops.mac_unauthorize(dev))
        content_after = ak.read_text()
        self.assertIn("ExistingKey", content_after)
        self.assertNotIn("deadbeef1234", content_after)


class TestPackageAndEnrollmentServer(IsolatedHomeTestCase):
    def test_package_zip_and_http_enrollment_hashes(self) -> None:
        reg = store.Registry.load()
        zip_path, doc = enroll.build_package(reg, mode="ask", default_mode="one-way")
        self.assertTrue(zip_path.exists())
        self.assertEqual(doc["mode"], "ask")
        self.assertTrue(doc["reusable"])

        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            expected = {
                "MacWinShare-Fleet/README.txt",
                "MacWinShare-Fleet/Install-Windows.cmd",
                "MacWinShare-Fleet/Install-Mac.command",
                "MacWinShare-Fleet/install-linux.sh",
                "MacWinShare-Fleet/setup-windows.ps1",
                "MacWinShare-Fleet/setup-unix.sh",
                "MacWinShare-Fleet/enroll.json",
                "MacWinShare-Fleet/enroll.env",
            }
            self.assertEqual(names, expected)
            # Unix scripts must carry +x permission in ZipInfo
            info_sh = zf.getinfo("MacWinShare-Fleet/setup-unix.sh")
            self.assertTrue((info_sh.external_attr >> 16) & 0o111)
            embedded = json.loads(zf.read("MacWinShare-Fleet/enroll.json").decode("utf-8"))
            self.assertEqual(embedded["token"], doc["token"])

        srv = enroll.EnrollmentServer(reg, doc, port=0)
        srv.start()
        try:
            cmds = enroll.one_liners(srv.primary_doc, "127.0.0.1", srv.port)
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/f/{doc['token']}/win.ps1", timeout=5) as resp:
                win_body = resp.read()
            self.assertEqual(hashlib.sha256(win_body).hexdigest().upper(), cmds["windows_sha256"])

            with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/f/{doc['token']}/unix.sh", timeout=5) as resp:
                unix_body = resp.read()
            self.assertEqual(hashlib.sha256(unix_body).hexdigest(), cmds["unix_sha256"])

            with urllib.request.urlopen(cmds["zip_url"], timeout=5) as resp:
                zbytes = resp.read()
            self.assertGreater(len(zbytes), 1000)

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/f/wrong-token/win.ps1", timeout=5)
            ctx.exception.close()
            self.assertEqual(ctx.exception.code, 404)

            # Short 1-click browser URL works on loopback/LAN and serves single-file .cmd/.sh
            with urllib.request.urlopen(cmds["short_url"], timeout=5) as resp:
                landing = resp.read().decode("utf-8")
            self.assertIn("Connect-Windows-OneWay.cmd", landing)
            self.assertIn("Connect-Windows-Bidirectional.cmd", landing)

            with urllib.request.urlopen(
                f"http://127.0.0.1:{srv.port}/f/{doc['token']}/Connect-Windows-OneWay.cmd", timeout=5
            ) as resp:
                cmd_body = resp.read().decode("utf-8")
            self.assertIn("# === MWSFLEET_PS_START ===", cmd_body)
            self.assertIn('"mode":"one-way"', cmd_body)
        finally:
            srv.stop()

    def test_oneclick_files_and_mode_lock_enforced(self) -> None:
        reg = store.Registry.load()
        out_dir = self.tmp / "oneclick_out"
        files, doc = enroll.build_oneclick(reg, output_dir=out_dir, mode="ask")
        self.assertIn("Connect-Windows-OneClick.cmd", files)
        self.assertIn("Connect-Windows-OneWay.cmd", files)
        self.assertIn("Connect-Windows-Bidirectional.cmd", files)
        self.assertIn("Connect-Mac-OneClick.command", files)
        self.assertIn("Connect-Linux-OneClick.sh", files)
        self.assertIn("HOW-TO-USE.md", files)
        # Generated Unix one-click scripts pass sh -n
        for k, p in files.items():
            if k.endswith((".command", ".sh")):
                r = subprocess.run(["sh", "-n", str(p)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"sh -n failed on {k}: {r.stderr}")

        # A one-way-locked enrollment must refuse to serve bidirectional 1-click download
        locked_dir = self.tmp / "locked_out"
        locked_files, locked_doc = enroll.build_oneclick(reg, output_dir=locked_dir, mode="one-way")
        self.assertIn("Connect-Windows-OneWay.cmd", locked_files)
        self.assertNotIn("Connect-Windows-Bidirectional.cmd", locked_files)
        srv = enroll.EnrollmentServer(reg, locked_doc, port=0)
        srv.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{srv.port}/f/{locked_doc['token']}/Connect-Windows-Bidirectional.cmd",
                    timeout=5,
                )
            ctx.exception.close()
            self.assertEqual(ctx.exception.code, 403)
        finally:
            srv.stop()


class TestMCPServerAndDeviceScripts(IsolatedHomeTestCase):
    def test_mcp_rpc_lifecycle(self) -> None:
        init_res = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "mws-fleet")

        tools_res = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertIn("fleet_list_devices", tool_names)
        self.assertIn("fleet_gpu_run", tool_names)
        self.assertIn("fleet_build_package", tool_names)

        pkg_res = mcp_server.handle_rpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "fleet_build_package", "arguments": {"mode": "ask"}},
        })
        self.assertFalse(pkg_res["result"]["isError"])
        payload = json.loads(pkg_res["result"]["content"][0]["text"])
        self.assertTrue(Path(payload["package_path"]).exists())

    def test_device_scripts_ascii_and_posix_syntax(self) -> None:
        for p in DEVICE_DIR.iterdir():
            raw = p.read_bytes()
            self.assertTrue(all(b < 128 for b in raw), f"non-ASCII byte in {p.name}")
            if p.suffix in (".sh", ".command"):
                r = subprocess.run(["sh", "-n", str(p)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"sh -n failed on {p.name}: {r.stderr}")


class TestFourEdgeCursorAndLiveRequests(IsolatedHomeTestCase):
    def test_four_edges_enter_and_return_symmetrically(self) -> None:
        from macwinshare.inputshare.controller import EdgeState

        now = [0.0]
        clk = lambda: now[0]

        # Right edge: Mac 1000x800, PC 1920x1080 sitting to the right
        st = EdgeState((1000, 800), (1920, 1080), clock=clk, edge="right")
        d = st.handle_move(999, 400, 20, 0)
        self.assertEqual(d.action, "enter")
        self.assertLess(d.x, 20)
        now[0] += 1.0
        st.handle_move(999, 400, -25, 0)  # parks at remote left edge (x=0)
        now[0] += 1.0
        d = st.handle_move(999, 400, -25, 0)
        self.assertEqual(d.action, "leave")
        self.assertGreater(d.local_x, 980)

        # Top edge: PC sitting above Mac
        st.set_edge("top")
        now[0] += 1.0
        d = st.handle_move(500, 0, 0, -20)
        self.assertEqual(d.action, "enter")
        self.assertGreater(d.y, 1060)

        # Bottom edge: PC sitting below Mac
        st_bot = EdgeState((1000, 800), (1920, 1080), clock=clk, edge="bottom")
        now[0] += 1.0
        d = st_bot.handle_move(500, 799, 0, 20)
        self.assertEqual(d.action, "enter")
        self.assertLess(d.y, 20)

    def test_requests_merge_display_layout_and_sync_input_edge(self) -> None:
        from types import SimpleNamespace
        from macwinshare.config import Config
        from macwinshare.node import Node, REQUESTS_NAME
        from macwinshare.util import home_dir

        class DummyBackend:
            name = "dummy"
            def read(self): return None
            def write(self, _): return True
            def change_token(self): return 0

        class DummyController:
            def __init__(self) -> None:
                self.edge = "left"
            def set_edge(self, e: str) -> None:
                self.edge = e

        cfg = Config(device_id="mac-1", device_name="Mac", secret="ABCDE-FGHIJ-KLMNO-PQRST")
        node = Node(cfg, backend=DummyBackend())
        node.controller = DummyController()
        fake_conn = SimpleNamespace(peer=SimpleNamespace(device_id="pc-1", name="PC"))
        node._input_target = lambda: fake_conn

        # 1. Move PC to right edge -> both input_edge and display_layout['pc-1'] update in lockstep
        req_path = home_dir() / REQUESTS_NAME
        req_path.write_text(json.dumps({
            "input_edge": "right",
            "input_target": "pc-1",
            "display_layout": {"pc-1": {"edge": "right", "offset": 0.1}},
        }), encoding="utf-8")
        self.assertTrue(node.apply_requests())
        self.assertEqual(node.cfg.input_edge, "right")
        self.assertEqual(node.controller.edge, "right")
        self.assertEqual(node.cfg.display_layout["pc-1"]["edge"], "right")

        # 2. Moving phone afterwards must merge without reverting pc-1 back to left
        req_path.write_text(json.dumps({
            "display_layout": {"phone-1": {"edge": "bottom", "offset": 0.5}},
        }), encoding="utf-8")
        self.assertTrue(node.apply_requests())
        self.assertEqual(node.cfg.input_edge, "right")
        self.assertEqual(node.cfg.display_layout["pc-1"]["edge"], "right")
        self.assertEqual(node.cfg.display_layout["phone-1"]["edge"], "bottom")

        # 3. Updating pc-1 edge via input_edge alone also keeps display_layout['pc-1'] synced
        req_path.write_text(json.dumps({"input_edge": "top"}), encoding="utf-8")
        self.assertTrue(node.apply_requests())
        self.assertEqual(node.cfg.input_edge, "top")
        self.assertEqual(node.controller.edge, "top")
        self.assertEqual(node.cfg.display_layout["pc-1"]["edge"], "top")

    def test_multi_edge_simultaneous_pc_and_android_routing(self) -> None:
        from macwinshare.inputshare.controller import EdgeState

        now = [0.0]
        clk = lambda: now[0]
        edges = {"left": (1920, 1080), "bottom": (1264, 2780)}
        st = EdgeState(
            (1440, 900),
            (1920, 1080),
            clock=clk,
            edge="left",
            edges_provider=lambda: edges,
        )

        # Cross left onto Windows PC (1920x1080)
        d1 = st.handle_move(0, 450, -25, 0)
        self.assertEqual(d1.action, "enter")
        self.assertEqual(d1.edge, "left")
        self.assertEqual(st.remote_w, 1920)
        self.assertEqual(st.remote_h, 1080)
        self.assertGreater(d1.x, 1900)

        # Return to Mac from left edge
        now[0] += 1.0
        st.handle_move(0, 450, 25, 0)  # hits remote right edge (1919)
        now[0] += 1.0
        d2 = st.handle_move(0, 450, 25, 0)
        self.assertEqual(d2.action, "leave")
        self.assertEqual(d2.edge, "left")

        # Move clear of left edge, then push bottom onto Android phone (1264x2780)
        now[0] += 1.0
        st.handle_move(720, 450, 100, 0)  # rearms
        now[0] += 1.0
        d3 = st.handle_move(720, 899, 0, 25)
        self.assertEqual(d3.action, "enter")
        self.assertEqual(d3.edge, "bottom")
        self.assertEqual(st.remote_w, 1264)
        self.assertEqual(st.remote_h, 2780)
        self.assertLess(d3.y, 20)

        # Push back up off top of phone to return to Mac
        now[0] += 1.0
        st.handle_move(720, 899, 0, -30)  # hits remote top edge (0)
        now[0] += 1.0
        d4 = st.handle_move(720, 899, 0, -25)
        self.assertEqual(d4.action, "leave")
        self.assertEqual(d4.edge, "bottom")
        self.assertGreater(d4.local_y, 880)

    def test_android_fleet_adb_device_and_termux_oneclick(self) -> None:
        reg = store.Registry()
        phone = store.Device(
            name="pixel-phone",
            id="and123456789",
            os="android",
            user="shell",
            host="192.0.2.42",
            hostname="pixel phone",
            port=5555,
            transport="adb",
            adb_serial="EMU123456",
        )
        reg.devices[phone.name] = phone
        reg.save()

        # ADB Android devices must NOT break ssh_config generation (skipped cleanly)
        ssh_cfg = store.ssh_config_path().read_text(encoding="utf-8")
        self.assertNotIn("Host pixel-phone", ssh_cfg)

        # One-click suite includes Connect-Android-Termux.sh with valid bash syntax
        files, _doc = enroll.build_oneclick(reg, output_dir=Path(self.tmp) / "oneclick")
        self.assertIn("Connect-Android-Termux.sh", files)
        termux = files["Connect-Android-Termux.sh"].read_text(encoding="utf-8")
        self.assertIn("pkg install -y openssh", termux)
        self.assertIn("sshd", termux)
        r = subprocess.run(["sh", "-n", str(files["Connect-Android-Termux.sh"])], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
