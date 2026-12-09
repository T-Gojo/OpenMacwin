// Typed wrappers over the Rust commands (src-tauri/src/commands.rs).
import { invoke } from "@tauri-apps/api/core";

export type ScreenEdge = "left" | "right" | "top" | "bottom";

export interface DisplayPlacement {
  edge: ScreenEdge;
  /** Normalized offset along the shared edge (-0.65 .. 0.65). */
  offset: number;
}

export interface Device {
  id?: string;
  name: string;
  platform: string;
  host?: string;
  via: string;
  controllable: boolean;
  screen?: [number, number] | null;
}

export interface ClipboardConfig {
  paused: boolean;
  send: boolean;
  receive: boolean;
  text: boolean;
  images: boolean;
  files: boolean;
}

export interface EdgeTarget {
  id: string;
  name: string;
  platform: string;
}

export interface DisplayMonitor {
  id: string;
  name: string;
  width: number;
  height: number;
  x: number;
  y: number;
  primary: boolean;
}

export interface InputConfig {
  enabled: boolean;
  state: string;
  edge: ScreenEdge;
  activeEdge?: ScreenEdge | null;
  edges?: Record<string, EdgeTarget>;
  target: string | null;
  targetId: string | null;
  preferredTarget: string;
  pointerSpeed: number;
  scrollSpeed: number;
  normaliseKeys: boolean;
  display?: string;
  primaryDevice?: string;
  canControl?: boolean;
  error: string | null;
}

export interface LastTransfer {
  direction: string;
  what: string;
  peers: number;
  at: number;
}

export interface Status {
  header: string;
  clipboard: string;
  input: string;
  phone: string;
  tooltip: string;
  daemonRunning: boolean;
  shareClipboard: boolean;
  shareInput: boolean;
  idle: boolean;
  deviceId?: string;
  platform?: string;
  primaryDevice?: string;
  displays?: DisplayMonitor[];
  devices: Device[];
  clipboardConfig?: ClipboardConfig;
  inputConfig?: InputConfig;
  lastTransfer?: LastTransfer | null;
  displayLayout?: Record<string, DisplayPlacement>;
}

export interface Settings {
  /** Set when the daemon's settings could not be read (not set up yet). */
  error: string | null;
  deviceId: string;
  deviceName: string;
  hasCode: boolean;
  autostart: boolean;
}

/** A saved change, and whether the daemon was restarted to use it. */
export interface Saved {
  restarted: boolean;
}

export interface FleetSummary {
  os?: string | null;
  cpu?: string | null;
  threads?: number | null;
  memMb?: number | null;
  gpus: string[];
  nvidia: boolean;
  cuda?: string | null;
  battery?: { pct?: number | null; charging?: boolean } | null;
  screen?: [number, number] | null;
  diskTotalGb?: number | null;
  diskFreeGb?: number | null;
}

export interface FleetDevice {
  name: string;
  id: string;
  os: string;
  user: string;
  host: string;
  hostname: string;
  port?: number;
  transport?: "ssh" | "adb" | string;
  adbSerial?: string;
  mode: "one-way" | "bidirectional" | string;
  admin: boolean;
  lastSeen: number;
  summary: FleetSummary;
}

export interface FleetOverview {
  devices: FleetDevice[];
  oneclickDir: string;
  oneclickFiles: string[];
  cliAvailable: boolean;
}

export interface LiveConfigPatch {
  clipboard_paused?: boolean;
  send_enabled?: boolean;
  receive_enabled?: boolean;
  sync_text?: boolean;
  sync_images?: boolean;
  sync_files?: boolean;
  input_share_enabled?: boolean;
  input_edge?: ScreenEdge;
  input_target?: string;
  input_pointer_speed?: number;
  input_scroll_speed?: number;
  input_normalise_keys?: boolean;
  primary_device?: string;
  input_display?: string;
  display_layout?: Record<string, DisplayPlacement>;
}

export const api = {
  status: () => invoke<Status>("get_status"),
  setWindowGlass: (on: boolean, dark: boolean | null) =>
    invoke<boolean>("set_window_glass", { on, dark }),
  launchedHidden: () => invoke<boolean>("launched_hidden"),
  settings: () => invoke<Settings>("get_settings"),
  setPairingCode: (code: string) => invoke<Saved>("set_pairing_code", { code }),
  setDeviceName: (name: string) => invoke<Saved>("set_device_name", { name }),
  setAutostart: (on: boolean) => invoke<boolean>("set_autostart", { on }),
  setSharing: (what: "clipboard" | "input", on: boolean) =>
    invoke<void>("set_sharing", { what, on }),
  updateLiveConfig: (patch: LiveConfigPatch) =>
    invoke<void>("update_live_config", { patch }),
  pairingQr: () => invoke<{ link: string; svg: string }>("pairing_qr"),
  fleet: () => invoke<FleetOverview>("get_fleet"),
  fleetSetMode: (device: string, mode: "one-way" | "bidirectional") =>
    invoke<string>("fleet_set_mode", { device, mode }),
  fleetBuildOneclick: (reveal: boolean) =>
    invoke<string>("fleet_build_oneclick", { reveal }),
  fleetRefreshInfo: (device: string) =>
    invoke<string>("fleet_refresh_info", { device }),
  fleetWake: (device: string) => invoke<string>("fleet_wake", { device }),
  fleetOpenSsh: (device: string) => invoke<void>("fleet_open_ssh", { device }),
  fleetEnrollAndroid: (wifi = true, enableCursor = false) =>
    invoke<string>("fleet_enroll_android", { wifi, enableCursor }),
};

export const errorText = (e: unknown) =>
  typeof e === "string" ? e : e instanceof Error ? e.message : String(e);
