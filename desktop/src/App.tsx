// Front end over the daemon's files (`status.json`, `requests.json`, `config.json`) and Fleet registry.
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  api,
  errorText,
  type ClipboardConfig,
  type DisplayMonitor,
  type DisplayPlacement,
  type FleetDevice,
  type FleetOverview,
  type InputConfig,
  type LiveConfigPatch,
  type Saved,
  type ScreenEdge,
  type Settings,
  type Status,
} from "./api";
import {
  isMacPlatform,
  useAppearance,
  type Appearance,
  type Theme,
  type VisualStyle,
} from "./appearance";
import { DeviceThumbnail } from "./DeviceVisuals";
import {
  buildWorkspaceNodes,
  DisplayStage,
  localPlatformLabel,
  type WorkspaceNode,
} from "./DisplayStage";
import {
  AndroidMark,
  AppleMark,
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Clipboard,
  Cpu,
  Download,
  FileText,
  FolderOpen,
  ImageIcon,
  Layers,
  LinuxMark,
  Lock,
  MacWinShareMark,
  MemoryStick,
  Monitor,
  MonitorSmartphone,
  Moon,
  MousePointer2,
  Network,
  NvidiaMark,
  PlatformMark,
  Power,
  QrCode,
  RefreshCw,
  Send,
  SettingsIcon,
  SlidersHorizontal,
  Smartphone,
  Sparkles,
  Sun,
  Terminal,
  Wifi,
  WindowsMark,
  X,
  Zap,
} from "./icons";

const QR_SHOWN_MS = 2 * 60 * 1000;
const PLATFORM: Record<string, string> = {
  android: "Android phone",
  macos: "Mac",
  windows: "Windows PC",
  linux: "Linux",
};
const EDGES: { id: ScreenEdge; label: string }[] = [
  { id: "left", label: "Left" },
  { id: "top", label: "Top" },
  { id: "bottom", label: "Bottom" },
  { id: "right", label: "Right" },
];

type Page = "devices" | "fleet" | "pairing" | "settings";
type Change = (run: () => Promise<Saved | void>, what: string) => Promise<boolean>;

function EdgeArrow({ edge, size = 13 }: { edge: ScreenEdge; size?: number }) {
  if (edge === "left") return <ArrowLeft size={size} strokeWidth={2} />;
  if (edge === "top") return <ArrowUp size={size} strokeWidth={2} />;
  if (edge === "bottom") return <ArrowDown size={size} strokeWidth={2} />;
  return <ArrowRight size={size} strokeWidth={2} />;
}

function sliderPercent(value: number, min: number, max: number): string {
  const clamped = Math.max(min, Math.min(max, value));
  return `${Math.round(((clamped - min) / (max - min)) * 100)}%`;
}

function Switch({
  title,
  description,
  checked,
  disabled,
  onChange,
}: {
  title: string;
  description?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <label className="switch-row">
      <span>
        <strong>{title}</strong>
        {description && <span className="description">{description}</span>}
      </span>
      <input
        className="switch"
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="switch-track" aria-hidden="true" />
    </label>
  );
}

function normalizeClipboardConfig(status: Status | null): ClipboardConfig {
  if (status?.clipboardConfig) return status.clipboardConfig;
  return {
    paused: !(status?.shareClipboard ?? true),
    send: true,
    receive: true,
    text: true,
    images: true,
    files: true,
  };
}

function normalizeInputConfig(status: Status | null): InputConfig {
  if (status?.inputConfig) return status.inputConfig;
  return {
    enabled: status?.shareInput ?? false,
    state: status?.shareInput ? "ready" : "off",
    edge: "left",
    target: null,
    targetId: null,
    preferredTarget: "",
    pointerSpeed: 1.0,
    scrollSpeed: 1.0,
    normaliseKeys: true,
    error: null,
  };
}

export default function App() {
  const mainRef = useRef<HTMLElement>(null);
  const { appearance, updateAppearance } = useAppearance();
  const [page, setPage] = useState<Page>("devices");
  const [status, setStatus] = useState<Status | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [fleet, setFleet] = useState<FleetOverview | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [note, setNote] = useState<{ text: string; error?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [selectedKey, setSelectedKey] = useState<string>("__mac__");
  const [showAddModal, setShowAddModal] = useState(false);
  const [optimisticLayout, setOptimisticLayout] = useState<
    Record<string, DisplayPlacement> | null
  >(null);
  const [optimisticInput, setOptimisticInput] = useState<Partial<InputConfig>>({});
  const pendingPatchRef = useRef<{
    until: number;
    expectedEdge?: ScreenEdge;
    expectedLayout?: Record<string, DisplayPlacement>;
  } | null>(null);

  const reconcileStatus = useCallback((s: Status) => {
    setStatus(s);
    setStatusError(null);
    const pending = pendingPatchRef.current;
    if (!pending) return;

    const edgeOk =
      !pending.expectedEdge ||
      (s.inputConfig?.edge ?? "left") === pending.expectedEdge;
    const layoutOk =
      !pending.expectedLayout ||
      Object.entries(pending.expectedLayout).every(([k, want]) => {
        const got = s.displayLayout?.[k];
        return (
          got &&
          got.edge === want.edge &&
          Math.abs((got.offset ?? 0) - (want.offset ?? 0)) < 0.05
        );
      });

    if ((edgeOk && layoutOk) || Date.now() >= pending.until) {
      pendingPatchRef.current = null;
      setOptimisticLayout(null);
      setOptimisticInput({});
    }
  }, []);

  const reloadSettings = useCallback(
    () =>
      api
        .settings()
        .then((s) => {
          setSettings(s);
          setSettingsError(null);
        })
        .catch((e) => setSettingsError(errorText(e))),
    [],
  );

  const reloadFleet = useCallback(
    () =>
      api
        .fleet()
        .then((f) => setFleet(f))
        .catch(() => {}),
    [],
  );

  useEffect(() => {
    let active = true;
    const poll = () => {
      void api
        .status()
        .then((s) => {
          if (active) reconcileStatus(s);
        })
        .catch((e) => {
          if (active) setStatusError(errorText(e));
        });
    };
    poll();
    void reloadSettings();
    void reloadFleet();
    const timer = window.setInterval(poll, 2000);
    const fleetTimer = window.setInterval(() => void reloadFleet(), 6000);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.clearInterval(fleetTimer);
    };
  }, [reloadSettings, reloadFleet, reconcileStatus]);

  useEffect(() => {
    if (!showAddModal) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setShowAddModal(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [showAddModal]);

  const change: Change = async (run, what) => {
    setBusy(true);
    setNote(null);
    try {
      const saved = await run();
      setNote({
        text: saved
          ? saved.restarted
            ? `${what} saved. OpenMacwin restarted.`
            : `${what} saved. Run ./mws stop, then ./mws start to apply it.`
          : `${what} updated.`,
      });
      await reloadSettings();
      await api
        .status()
        .then(setStatus)
        .catch(() => {});
      return true;
    } catch (e) {
      setNote({ text: errorText(e), error: true });
      return false;
    } finally {
      setBusy(false);
    }
  };

  const applyLivePatch = useCallback(
    async (patch: LiveConfigPatch, feedback?: string) => {
      try {
        await api.updateLiveConfig(patch);
        if (feedback) setNote({ text: feedback });
        // Give the daemon one 250ms tick to consume requests.json before checking confirmation.
        window.setTimeout(() => {
          void api
            .status()
            .then(reconcileStatus)
            .catch(() => {});
        }, 350);
      } catch (e) {
        pendingPatchRef.current = null;
        setOptimisticLayout(null);
        setOptimisticInput({});
        setNote({ text: errorText(e), error: true });
      }
    },
    [reconcileStatus],
  );

  const ready = Boolean(status?.daemonRunning && !statusError);
  const phones = ready
    ? status!.devices.filter((device) => device.platform === "android")
    : [];

  const clipCfg = normalizeClipboardConfig(status);
  const baseInputCfg = normalizeInputConfig(status);
  const inputCfg: InputConfig = { ...baseInputCfg, ...optimisticInput };
  const layout: Record<string, DisplayPlacement> =
    optimisticLayout ?? status?.displayLayout ?? {};
  const localPlatform = status?.platform || (isMacPlatform ? "macos" : "windows");
  const localDeviceId = status?.deviceId || settings?.deviceId || "";
  const [optimisticPrimary, setOptimisticPrimary] = useState<string | null>(null);
  const primaryDeviceId =
    optimisticPrimary ??
    status?.primaryDevice ??
    status?.inputConfig?.primaryDevice ??
    localDeviceId;
  const localDisplays = status?.displays ?? [];

  useEffect(() => {
    if (optimisticPrimary && status?.primaryDevice) {
      const target = optimisticPrimary === "self" ? localDeviceId : optimisticPrimary;
      if (status.primaryDevice === target) {
        setOptimisticPrimary(null);
      }
    }
  }, [optimisticPrimary, status?.primaryDevice, localDeviceId]);

  const nodes = useMemo(
    () =>
      buildWorkspaceNodes(
        ready ? status?.devices ?? [] : [],
        fleet?.devices ?? [],
      ),
    [ready, status?.devices, fleet?.devices],
  );

  const handleSetPrimary = useCallback(
    (targetId: string) => {
      const norm = targetId.trim() || "self";
      setOptimisticPrimary(norm);
      const isSelf = norm === "self" || norm === "__mac__" || norm === localDeviceId;
      const targetName = isSelf
        ? settings?.deviceName || localPlatformLabel(localPlatform)
        : nodes.find((n) => n.key === norm || n.targetKey === norm)?.displayName || norm;
      void applyLivePatch(
        { primary_device: isSelf ? "self" : norm },
        `${targetName} is now the Primary device.`,
      );
      window.setTimeout(() => setOptimisticPrimary(null), 3500);
    },
    [localDeviceId, localPlatform, settings?.deviceName, nodes, applyLivePatch],
  );

  const handleSelectDisplay = useCallback(
    (displayId: string, label: string) => {
      void applyLivePatch(
        { input_display: displayId },
        `Primary input monitor set to ${label}.`,
      );
    },
    [applyLivePatch],
  );

  // Auto-select the first external computer on initial load so its controls are front-and-center.
  const autoSelectedRef = useRef(false);
  useEffect(() => {
    if (!autoSelectedRef.current && nodes.length > 0) {
      const firstPc = nodes.find((n) => n.platform !== "android") ?? nodes[0];
      setSelectedKey(firstPc.key);
      autoSelectedRef.current = true;
    } else if (
      selectedKey !== "__mac__" &&
      nodes.length > 0 &&
      !nodes.some((n) => n.key === selectedKey)
    ) {
      setSelectedKey("__mac__");
    }
  }, [nodes, selectedKey]);

  useEffect(() => {
    mainRef.current?.scrollTo(0, 0);
  }, [page]);

  const handleArrange = useCallback(
    (
      node: WorkspaceNode,
      placement: DisplayPlacement,
      nextLayout: Record<string, DisplayPlacement>,
    ) => {
      setOptimisticLayout(nextLayout);
      // Send only the moved node's layout entry (daemon & Rust merge per-device keys),
      // so moving a phone never overwrites a PC's edge with stale state.
      const singleLayout: Record<string, DisplayPlacement> = {
        [node.key]: placement,
      };
      const patch: LiveConfigPatch = { display_layout: singleLayout };
      let msg = `${node.displayName} placed on the ${placement.edge} edge.`;
      if (node.platform !== "android") {
        setOptimisticInput({
          edge: placement.edge,
          target: node.displayName,
          targetId: node.key,
        });
        patch.input_edge = placement.edge;
        patch.input_target = node.targetKey;
        msg = `${node.displayName} snapped to ${placement.edge} edge — cursor crosses ${placement.edge}.`;
      } else if (node.controllable) {
        msg = `${node.displayName} snapped to ${placement.edge} edge — push Mac pointer ${placement.edge} to control phone.`;
      }
      pendingPatchRef.current = {
        until: Date.now() + 3000,
        expectedEdge: node.platform !== "android" ? placement.edge : undefined,
        expectedLayout: singleLayout,
      };
      void applyLivePatch(patch, msg);
    },
    [applyLivePatch],
  );

  const selectedNode =
    selectedKey === "__mac__"
      ? null
      : nodes.find((n) => n.key === selectedKey) ?? null;

  const titles: Record<Page, [string, string]> = {
    devices: [
      "Displays & Services",
      "Arrange your screens, cursor edge, clipboard, and remote PCs visually.",
    ],
    fleet: [
      "Fleet & 1-Click Setup",
      "One-time admin setup files, SSH control modes, and remote NVIDIA GPUs.",
    ],
    pairing: ["Pair a phone", "Bring your Android phone into the loop."],
    settings: ["Settings", "Appearance, Mac identity, and local Wi-Fi pairing code."],
  };

  return (
    <div className="app-shell">
      {/* Persistent polite live region for assistive tech */}
      <div className="sr-only" role="status" aria-live="polite">
        {note && !note.error ? note.text : ""}
      </div>

      <aside className="sidebar">
        <div className="titlebar-spacer" data-tauri-drag-region />
        <div className="brand">
          <span className="brand-mark">
            <MacWinShareMark size={26} />
          </span>
          <span>
            OpenMacwin
            <span className="brand-caption">Displays, KVM &amp; Fleet</span>
          </span>
        </div>

        <div className="sidebar-section-label">Workspace</div>
        <nav aria-label="Main navigation">
          {(
            [
              ["devices", "Displays", MonitorSmartphone],
              ["fleet", "Fleet & 1-Click", Network],
              ["pairing", "Pair a phone", QrCode],
              ["settings", "Settings", SlidersHorizontal],
            ] as const
          ).map(([id, label, NavIcon]) => (
            <button
              key={id}
              type="button"
              className={`nav-item ${page === id ? "selected" : ""}`}
              aria-current={page === id ? "page" : undefined}
              onClick={() => {
                setPage(id);
                setNote(null);
              }}
            >
              <NavIcon size={16} strokeWidth={1.85} />
              <span>{label}</span>
              {id === "devices" && nodes.length > 0 && (
                <span className="nav-badge">{nodes.length}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="sidebar-bottom">
          <div className="sidebar-phone" aria-label="Phone status">
            <span className={`phone-state ${phones.length ? "connected" : ""}`}>
              <span className={`dot ${phones.length ? "live" : ""}`} />
              {statusError
                ? "Phone status unavailable"
                : !status
                  ? "Checking phone…"
                  : phones.length
                    ? "Phone connected"
                    : "No phone connected"}
            </span>
            {phones.length > 0 && (
              <div className="sidebar-phone-body">
                <DeviceThumbnail platform="android" size="sm" online />
                <div className="sidebar-phone-copy">
                  <strong className="phone-name">
                    {phones[0].name}
                    {phones.length > 1 ? ` +${phones.length - 1}` : ""}
                  </strong>
                  <span className="description">Paired &amp; connected</span>
                </div>
              </div>
            )}
          </div>
          <div className="local-identity">
            <DeviceThumbnail platform="macos" size="sm" online={ready} />
            <span>
              <strong>{settings?.deviceName || "This Mac"}</strong>
              <span className="description">Main controller</span>
            </span>
          </div>
          <div className="service-state">
            <span className={`dot ${ready ? "live" : ""}`} />
            {statusError
              ? "Status unavailable"
              : status
                ? ready
                  ? "Daemon running"
                  : "Sharing service offline"
                : "Connecting…"}
          </div>
        </div>
      </aside>

      <div className="workspace">
        <div className="toolbar" data-tauri-drag-region>
          <div className="toolbar-status" data-tauri-drag-region>
            <span className={`dot ${ready ? "live" : ""}`} />
            <span>
              {ready
                ? `${nodes.length} device${nodes.length === 1 ? "" : "s"} in workspace`
                : "Daemon offline"}
            </span>
            {ready && (
              <span className="toolbar-pill">
                <Wifi size={11} strokeWidth={2} />
                Local Wi-Fi
              </span>
            )}
          </div>
          <div className="toolbar-quick">
            <button
              type="button"
              className={`toolbar-toggle ${status?.shareClipboard ? "on" : ""}`}
              disabled={!ready || busy}
              onClick={() =>
                void change(
                  () => api.setSharing("clipboard", !(status?.shareClipboard ?? false)),
                  "Clipboard sharing",
                )
              }
            >
              <Clipboard size={13} strokeWidth={1.9} />
              <span>Clipboard {status?.shareClipboard ? "On" : "Off"}</span>
            </button>
            <button
              type="button"
              className={`toolbar-toggle ${inputCfg.enabled ? "on" : ""}`}
              disabled={!ready || busy}
              onClick={() =>
                void change(
                  () => api.setSharing("input", !inputCfg.enabled),
                  "Cursor & keyboard control",
                )
              }
            >
              <MousePointer2 size={13} strokeWidth={1.9} />
              <span>
                Cursor{" "}
                {inputCfg.enabled
                  ? Object.keys(inputCfg.edges ?? {}).length > 1
                    ? `(${Object.keys(inputCfg.edges ?? {}).length} edges)`
                    : `(${inputCfg.edge})`
                  : "Off"}
              </span>
            </button>
          </div>
        </div>

        <main ref={mainRef}>
          <header className="page-header">
            <div>
              <h1>{titles[page][0]}</h1>
              <p>{titles[page][1]}</p>
            </div>
            {page === "devices" && (
              <div className="header-actions">
                <button
                  type="button"
                  className="button"
                  onClick={() => setPage("pairing")}
                >
                  <Smartphone size={14} strokeWidth={1.9} />
                  Pair a phone
                </button>
              </div>
            )}
          </header>

          {statusError && (
            <div className="notice error" role="alert">
              Couldn’t refresh the device status. {statusError}
            </div>
          )}

          {note && (
            <div
              className={`notice result ${note.error ? "error" : ""}`}
              role={note.error ? "alert" : undefined}
            >
              <span>{note.text}</span>
              <button
                type="button"
                className="dismiss"
                aria-label="Dismiss message"
                onClick={() => setNote(null)}
              >
                <X size={15} strokeWidth={2} />
              </button>
            </div>
          )}

          {page === "devices" ? (
            <>
              {status && !status.daemonRunning && (
                <div className="notice">
                  Start the background sharing service with{" "}
                  <code>./mws start</code> to activate live clipboard and cursor
                  crossing.
                </div>
              )}

              <DisplayStage
                macName={settings?.deviceName || localPlatformLabel(localPlatform)}
                localPlatform={localPlatform}
                localDeviceId={localDeviceId}
                primaryDeviceId={primaryDeviceId}
                daemonRunning={ready}
                shareClipboard={status?.shareClipboard ?? false}
                inputConfig={inputCfg}
                nodes={nodes}
                layout={layout}
                selectedKey={selectedKey}
                onSelect={setSelectedKey}
                onSetPrimary={handleSetPrimary}
                onArrange={handleArrange}
                onAddDevice={() => setShowAddModal(true)}
              />

              <DeviceInspector
                macName={settings?.deviceName || localPlatformLabel(localPlatform)}
                localPlatform={localPlatform}
                localDeviceId={localDeviceId}
                primaryDeviceId={primaryDeviceId}
                displays={localDisplays}
                ready={ready}
                busy={busy}
                status={status}
                node={selectedNode}
                clipCfg={clipCfg}
                inputCfg={inputCfg}
                placement={
                  selectedNode
                    ? layout[selectedNode.key] ?? {
                        edge: inputCfg.edge || "left",
                        offset: 0,
                      }
                    : null
                }
                onSetPrimary={handleSetPrimary}
                onSelectDisplay={handleSelectDisplay}
                onArrangeEdge={(edge) => {
                  if (!selectedNode) return;
                  const cur = layout[selectedNode.key] ?? { edge, offset: 0 };
                  handleArrange(
                    selectedNode,
                    { edge, offset: cur.offset },
                    { ...layout, [selectedNode.key]: { edge, offset: cur.offset } },
                  );
                }}
                onPatchLive={applyLivePatch}
                onToggleMain={(what, on, label) =>
                  void change(() => api.setSharing(what, on), label)
                }
                onOpenPairing={() => setPage("pairing")}
                onOpenSettings={() => setPage("settings")}
                onOpenFleet={() => setPage("fleet")}
                onFleetUpdated={() => void reloadFleet()}
                onNotify={(text, error) => setNote({ text, error })}
              />
            </>
          ) : page === "fleet" ? (
            <FleetPanel
              fleet={fleet}
              onRefresh={() => void reloadFleet()}
              onNotify={(text, error) => setNote({ text, error })}
            />
          ) : settingsError || settings?.error ? (
            <div className="notice error" role="alert">
              <h2>Settings unavailable</h2>
              <p>{settingsError || settings?.error}</p>
              <button
                type="button"
                className="button"
                onClick={() => void reloadSettings()}
              >
                Try again
              </button>
            </div>
          ) : !settings ? (
            <div className="panel empty-state">Loading settings…</div>
          ) : page === "pairing" ? (
            <Pairing
              settings={settings}
              status={status}
              statusError={!!statusError}
              onSettings={() => setPage("settings")}
            />
          ) : (
            <SettingsPanel
              settings={settings}
              appearance={appearance}
              onAppearance={updateAppearance}
              change={change}
              busy={busy}
            />
          )}

          <footer>
            <span>OpenMacwin</span>
            <span>Mac · Windows · Linux · Android</span>
          </footer>
        </main>
      </div>

      {showAddModal && (
        <AddDeviceModal
          fleet={fleet}
          onClose={() => setShowAddModal(false)}
          onPairPhone={() => {
            setShowAddModal(false);
            setPage("pairing");
          }}
          onOpenFleet={() => {
            setShowAddModal(false);
            setPage("fleet");
          }}
          onFleetUpdated={() => void reloadFleet()}
          onNotify={(text, error) => setNote({ text, error })}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Selected Device Visual Service Configurator
// ---------------------------------------------------------------------------

function DeviceInspector({
  macName,
  localPlatform,
  localDeviceId,
  primaryDeviceId,
  displays,
  ready,
  busy,
  status,
  node,
  clipCfg,
  inputCfg,
  placement,
  onSetPrimary,
  onSelectDisplay,
  onArrangeEdge,
  onPatchLive,
  onToggleMain,
  onOpenPairing,
  onOpenSettings,
  onOpenFleet,
  onFleetUpdated,
  onNotify,
}: {
  macName: string;
  localPlatform: string;
  localDeviceId: string;
  primaryDeviceId: string;
  displays: DisplayMonitor[];
  ready: boolean;
  busy: boolean;
  status: Status | null;
  node: WorkspaceNode | null;
  clipCfg: ClipboardConfig;
  inputCfg: InputConfig;
  placement: DisplayPlacement | null;
  onSetPrimary: (targetId: string) => void;
  onSelectDisplay: (displayId: string, label: string) => void;
  onArrangeEdge: (edge: ScreenEdge) => void;
  onPatchLive: (patch: LiveConfigPatch, feedback?: string) => Promise<void>;
  onToggleMain: (what: "clipboard" | "input", on: boolean, label: string) => void;
  onOpenPairing: () => void;
  onOpenSettings: () => void;
  onOpenFleet: () => void;
  onFleetUpdated: () => void;
  onNotify: (text: string, error?: boolean) => void;
}) {
  const [fleetBusy, setFleetBusy] = useState(false);
  const localTag = localPlatformLabel(localPlatform);
  const isLocalPrimary =
    !primaryDeviceId ||
    primaryDeviceId === "self" ||
    primaryDeviceId === "__mac__" ||
    primaryDeviceId === localDeviceId;
  const isNodePrimary = (n: WorkspaceNode) =>
    Boolean(
      primaryDeviceId &&
        !isLocalPrimary &&
        (n.key === primaryDeviceId ||
          n.targetKey === primaryDeviceId ||
          n.displayName.toLowerCase() === primaryDeviceId.toLowerCase()),
    );

  const switchFleetMode = async (
    fleetDev: FleetDevice,
    mode: "one-way" | "bidirectional",
  ) => {
    if (fleetDev.mode === mode || fleetBusy) return;
    setFleetBusy(true);
    try {
      await api.fleetSetMode(fleetDev.name, mode);
      onFleetUpdated();
      onNotify(
        mode === "bidirectional"
          ? `${fleetDev.name} is now Bidirectional (Mac <-> device).`
          : `${fleetDev.name} is now One-Way (only this Mac controls it).`,
      );
    } catch (e) {
      onNotify(errorText(e), true);
    } finally {
      setFleetBusy(false);
    }
  };

  // Selected: Android Phone
  if (node && node.platform === "android") {
    const fleetDev = node.fleet;
    const phoneEdge = placement?.edge ?? "bottom";
    const screenRes = node.screen ?? fleetDev?.summary?.screen ?? null;
    const ramGb = fleetDev?.summary?.memMb
      ? `${Math.round(fleetDev.summary.memMb / 1024)} GB RAM`
      : null;
    const bat = fleetDev?.summary?.battery;
    const isPhoneControlling =
      inputCfg.state === "controlling" &&
      (inputCfg.activeEdge === phoneEdge || inputCfg.targetId === node.key);

    const connectAndroid = async (enableCursor: boolean) => {
      if (fleetBusy) return;
      setFleetBusy(true);
      try {
        await api.fleetEnrollAndroid(true, enableCursor);
        onFleetUpdated();
        onNotify(
          enableCursor
            ? `${node.displayName} Wi-Fi terminal & Mac cursor control enabled.`
            : `${node.displayName} Wi-Fi ADB terminal connected.`,
        );
      } catch (e) {
        onNotify(errorText(e), true);
      } finally {
        setFleetBusy(false);
      }
    };

    return (
      <section className="inspector" aria-label={`Configure ${node.displayName}`}>
        <div className="inspector-header">
          <div className="inspector-title">
            <DeviceThumbnail
              platform="android"
              size="lg"
              online={node.onlineClipboard || Boolean(fleetDev)}
            />
            <div className="inspector-meta">
              <h2>{node.displayName}</h2>
              <div className="spec-strip">
                <span className="spec-chip">
                  <PlatformMark platform="android" size={12} />
                  {fleetDev?.summary?.os || "Android phone"}
                </span>
                <span className="spec-chip">
                  <Wifi size={12} />
                  Local Wi-Fi
                  {node.host ? ` · ${node.host}` : ""}
                </span>
                {screenRes && (
                  <span className="spec-chip tabular">
                    <Monitor size={12} />
                    {screenRes[0]}×{screenRes[1]}
                  </span>
                )}
                {ramGb && (
                  <span className="spec-chip tabular">
                    <MemoryStick size={12} />
                    {ramGb}
                  </span>
                )}
                {bat?.pct != null && (
                  <span className="spec-chip tabular">
                    <Zap size={12} />
                    {bat.pct}%{bat.charging ? " ⚡" : ""}
                  </span>
                )}
                {fleetDev?.summary?.cpu && (
                  <span className="spec-chip">
                    <Cpu size={12} />
                    {fleetDev.summary.cpu}
                  </span>
                )}
              </div>
            </div>
          </div>
          <div className="inspector-header-actions">
            {isNodePrimary(node) ? (
              <span className="badge accent">Primary device</span>
            ) : (
              <button
                type="button"
                className="button"
                disabled={!ready || busy}
                onClick={() => onSetPrimary(node.targetKey)}
              >
                <Sparkles size={13} strokeWidth={2} />
                Make Primary
              </button>
            )}
            <div className="segmented" role="group" aria-label="Stage position">
              {EDGES.map((e) => (
                <button
                  key={e.id}
                  type="button"
                  className={phoneEdge === e.id ? "active" : ""}
                  onClick={() => onArrangeEdge(e.id)}
                >
                  <EdgeArrow edge={e.id} size={12} />
                  {e.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="service-grid">
          {/* Card 1: Mac -> Android Cursor & Keyboard Control */}
          <div className="panel service-card">
            <div className="card-head">
              <span className="card-icon">
                <MousePointer2 size={15} strokeWidth={1.9} />
              </span>
              <h3>Mac Cursor &amp; Keyboard</h3>
              <span
                className={`badge ${
                  isPhoneControlling
                    ? "positive"
                    : inputCfg.enabled && node.controllable
                      ? "accent"
                      : ""
                }`}
              >
                {isPhoneControlling
                  ? "Controlling now"
                  : inputCfg.enabled && node.controllable
                    ? `${phoneEdge} edge armed`
                    : node.controllable
                      ? "Paused"
                      : "Enable on phone"}
              </span>
            </div>

            <Switch
              title="Control phone with Mac pointer & keyboard"
              description={
                node.controllable
                  ? `Push your pointer off the ${phoneEdge} edge of ${macName} to control ${node.displayName}. Left-click taps/drags, right-click goes Back, middle-click goes Home, and Mac typing + Fn dictation work in focused fields.`
                  : "Turn on “OpenMacwin cursor & keyboard” in Settings → Accessibility on your phone, or enable it over ADB below."
              }
              checked={inputCfg.enabled && node.controllable}
              disabled={!ready || busy || !node.controllable}
              onChange={(on) =>
                onToggleMain("input", on, "Keyboard and mouse sharing")
              }
            />

            {node.controllable ? (
              <div className="slider-group">
                <div className="slider-row">
                  <label htmlFor="phone-ptr-speed">
                    <span>Pointer speed</span>
                    <strong className="tabular">
                      {inputCfg.pointerSpeed.toFixed(1)}×
                    </strong>
                  </label>
                  <input
                    id="phone-ptr-speed"
                    type="range"
                    min="0.4"
                    max="3.0"
                    step="0.1"
                    value={inputCfg.pointerSpeed}
                    style={{
                      ["--pct" as string]: sliderPercent(inputCfg.pointerSpeed, 0.4, 3.0),
                    }}
                    disabled={!ready}
                    onChange={(e) =>
                      void onPatchLive({
                        input_pointer_speed: parseFloat(e.target.value),
                      })
                    }
                  />
                </div>
                <div className="slider-row">
                  <label htmlFor="phone-scr-speed">
                    <span>Trackpad scroll speed</span>
                    <strong className="tabular">
                      {inputCfg.scrollSpeed.toFixed(1)}×
                    </strong>
                  </label>
                  <input
                    id="phone-scr-speed"
                    type="range"
                    min="0.4"
                    max="2.5"
                    step="0.1"
                    value={inputCfg.scrollSpeed}
                    style={{
                      ["--pct" as string]: sliderPercent(inputCfg.scrollSpeed, 0.4, 2.5),
                    }}
                    disabled={!ready}
                    onChange={(e) =>
                      void onPatchLive({
                        input_scroll_speed: parseFloat(e.target.value),
                      })
                    }
                  />
                </div>
              </div>
            ) : (
              <div className="card-actions">
                <button
                  type="button"
                  className="button primary"
                  disabled={fleetBusy}
                  onClick={() => void connectAndroid(true)}
                >
                  <MousePointer2 size={14} strokeWidth={2} />
                  Enable Cursor via ADB
                </button>
              </div>
            )}
          </div>

          {/* Right stack: Shared Clipboard + Android Terminal & SSH */}
          <div className="service-stack">
            <div className="panel service-card">
              <div className="card-head">
                <span className="card-icon">
                  <Clipboard size={15} strokeWidth={1.9} />
                </span>
                <h3>Shared Clipboard &amp; Images</h3>
                <span className="badge positive">Connected</span>
              </div>
              <p className="description">
                Text, screenshots, and shared images cross automatically between{" "}
                {macName} and {node.displayName}.
              </p>
              <Switch
                title="Clipboard sync"
                description={status?.clipboard || "Share copied text and images."}
                checked={!clipCfg.paused}
                disabled={!ready || busy}
                onChange={(on) => onToggleMain("clipboard", on, "Clipboard sharing")}
              />
            </div>

            <div className="panel service-card">
              <div className="card-head">
                <span className="card-icon">
                  <Terminal size={15} strokeWidth={1.9} />
                </span>
                <h3>Android Terminal &amp; SSH</h3>
                {fleetDev ? (
                  <span className="badge positive">
                    {fleetDev.transport === "adb" ? "ADB Wi-Fi Ready" : "SSH Ready"}
                  </span>
                ) : (
                  <span className="badge">Not linked</span>
                )}
              </div>

              {fleetDev ? (
                <>
                  <p className="description">
                    {fleetDev.transport === "adb"
                      ? `Open a live Android shell on ${node.displayName} via Wi-Fi/USB ADB, or run Connect-Android-Termux.sh in Termux for full Linux SSH (port 8022).`
                      : `Direct OpenSSH connection to ${node.displayName} (port ${fleetDev.port || 8022}).`}
                  </p>
                  <div className="card-actions">
                    <button
                      type="button"
                      className="button primary"
                      onClick={() =>
                        void api
                          .fleetOpenSsh(fleetDev.name)
                          .catch((e) => onNotify(errorText(e), true))
                      }
                    >
                      <Terminal size={14} strokeWidth={2} />
                      Open Terminal
                    </button>
                    <button
                      type="button"
                      className="button"
                      disabled={fleetBusy}
                      onClick={() => {
                        setFleetBusy(true);
                        void api
                          .fleetRefreshInfo(fleetDev.name)
                          .then(() => {
                            onFleetUpdated();
                            onNotify(`Refreshed phone telemetry for ${fleetDev.name}.`);
                          })
                          .catch((e) => onNotify(errorText(e), true))
                          .finally(() => setFleetBusy(false));
                      }}
                    >
                      <RefreshCw size={14} strokeWidth={2} />
                      Refresh Info
                    </button>
                    <button type="button" className="button" onClick={onOpenPairing}>
                      <QrCode size={14} strokeWidth={2} />
                      QR Pairing
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <p className="description">
                    Connect once over USB or Wireless Debugging to open a live Android
                    shell from your Mac, inspect battery/RAM/storage, and sync files over Wi-Fi.
                  </p>
                  <div className="card-actions">
                    <button
                      type="button"
                      className="button primary"
                      disabled={fleetBusy}
                      onClick={() => void connectAndroid(false)}
                    >
                      <Terminal size={14} strokeWidth={2} />
                      Connect Phone Terminal
                    </button>
                    <button type="button" className="button" onClick={onOpenPairing}>
                      <QrCode size={14} strokeWidth={2} />
                      QR Pairing
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      </section>
    );
  }

  // Selected: External Computer (Windows / Linux / another Mac)
  if (node) {
    const fleetDev = node.fleet;
    const gpuLabel = fleetDev?.summary?.gpus?.[0] ?? null;
    const ramGb = fleetDev?.summary?.memMb
      ? `${Math.round(fleetDev.summary.memMb / 1024)} GB RAM`
      : null;

    return (
      <section className="inspector" aria-label={`Configure ${node.displayName}`}>
        <div className="inspector-header">
          <div className="inspector-title">
            <DeviceThumbnail
              platform={node.platform}
              size="lg"
              online={node.onlineClipboard || Boolean(fleetDev)}
              nvidia={Boolean(fleetDev?.summary?.nvidia)}
            />
            <div className="inspector-meta">
              <h2>{node.displayName}</h2>
              <div className="spec-strip">
                <span className="spec-chip">
                  <PlatformMark platform={node.platform} size={12} />
                  {PLATFORM[node.platform] ?? node.platform}
                </span>
                {node.host && (
                  <span className="spec-chip">
                    <Wifi size={12} />
                    {node.host}
                  </span>
                )}
                {node.screen && (
                  <span className="spec-chip tabular">
                    <Monitor size={12} />
                    {node.screen[0]}×{node.screen[1]}
                  </span>
                )}
                {fleetDev?.summary?.cpu && (
                  <span className="spec-chip">
                    <Cpu size={12} />
                    {fleetDev.summary.cpu}
                  </span>
                )}
                {ramGb && (
                  <span className="spec-chip tabular">
                    <MemoryStick size={12} />
                    {ramGb}
                  </span>
                )}
                {gpuLabel && (
                  <span className={`spec-chip ${fleetDev?.summary?.nvidia ? "gpu-chip" : ""}`}>
                    {fleetDev?.summary?.nvidia ? <NvidiaMark size={12} /> : <Zap size={12} />}
                    {gpuLabel}
                  </span>
                )}
              </div>
            </div>
          </div>

          <div className="inspector-header-actions">
            {isNodePrimary(node) ? (
              <span className="badge accent">Primary device</span>
            ) : (
              <button
                type="button"
                className="button"
                disabled={!ready || busy}
                onClick={() => onSetPrimary(node.targetKey)}
              >
                <Sparkles size={13} strokeWidth={2} />
                Make Primary
              </button>
            )}
            <div className="segmented" role="group" aria-label="Crossing edge">
              {EDGES.map((e) => (
                <button
                  key={e.id}
                  type="button"
                  className={placement?.edge === e.id ? "active" : ""}
                  onClick={() => onArrangeEdge(e.id)}
                >
                  <EdgeArrow edge={e.id} size={12} />
                  {e.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="service-grid">
          {/* Card 1: Cursor & Keyboard Control (Software KVM) */}
          <div className="panel service-card">
            <div className="card-head">
              <span className="card-icon">
                <MousePointer2 size={15} strokeWidth={1.9} />
              </span>
              <h3>Cursor &amp; Keyboard Control</h3>
              <span
                className={`badge ${
                  inputCfg.state === "controlling"
                    ? "positive"
                    : inputCfg.enabled && node.controllable
                      ? "accent"
                      : ""
                }`}
              >
                {inputCfg.state === "controlling"
                  ? "Controlling now"
                  : inputCfg.enabled && node.controllable
                    ? `${inputCfg.edge} edge armed`
                    : node.controllable
                      ? "Paused"
                      : "Clipboard / SSH only"}
              </span>
            </div>

            <Switch
              title="Share Mac keyboard & trackpad"
              description={
                node.controllable
                  ? `Push your pointer off the ${inputCfg.edge} edge of ${macName} to drive ${node.displayName}.`
                  : "Start MacWinShare on that PC to enable live cursor crossing."
              }
              checked={inputCfg.enabled}
              disabled={!ready || busy}
              onChange={(on) =>
                onToggleMain("input", on, "Keyboard and mouse sharing")
              }
            />

            {inputCfg.error && (
              <div className="inline-warning">
                Grant Accessibility &amp; Input Monitoring to{" "}
                <code>~/Applications/MacWinShare.app</code> in System Settings.
              </div>
            )}

            <div className="slider-group">
              <div className="slider-row">
                <label htmlFor="ptr-speed">
                  <span>Pointer speed</span>
                  <strong className="tabular">
                    {inputCfg.pointerSpeed.toFixed(1)}×
                  </strong>
                </label>
                <input
                  id="ptr-speed"
                  type="range"
                  min="0.4"
                  max="3.0"
                  step="0.1"
                  value={inputCfg.pointerSpeed}
                  style={{
                    ["--pct" as string]: sliderPercent(inputCfg.pointerSpeed, 0.4, 3.0),
                  }}
                  disabled={!ready}
                  onChange={(e) =>
                    void onPatchLive({
                      input_pointer_speed: parseFloat(e.target.value),
                    })
                  }
                />
              </div>

              <div className="slider-row">
                <label htmlFor="scr-speed">
                  <span>Trackpad scroll speed</span>
                  <strong className="tabular">
                    {inputCfg.scrollSpeed.toFixed(1)}×
                  </strong>
                </label>
                <input
                  id="scr-speed"
                  type="range"
                  min="0.4"
                  max="2.5"
                  step="0.1"
                  value={inputCfg.scrollSpeed}
                  style={{
                    ["--pct" as string]: sliderPercent(inputCfg.scrollSpeed, 0.4, 2.5),
                  }}
                  disabled={!ready}
                  onChange={(e) =>
                    void onPatchLive({
                      input_scroll_speed: parseFloat(e.target.value),
                    })
                  }
                />
              </div>
            </div>

            <Switch
              title="Mac shortcuts & Fn voice dictation"
              description="Maps Cmd to Ctrl, Control+V to Win+V history, and relays Fn dictation."
              checked={inputCfg.normaliseKeys}
              disabled={!ready}
              onChange={(on) =>
                void onPatchLive(
                  { input_normalise_keys: on },
                  `Mac shortcut translation ${on ? "enabled" : "disabled"}.`,
                )
              }
            />
          </div>

          {/* Card 2: Clipboard & File Sharing + Fleet SSH */}
          <div className="service-stack">
            <div className="panel service-card">
              <div className="card-head">
                <span className="card-icon">
                  <Clipboard size={15} strokeWidth={1.9} />
                </span>
                <h3>Clipboard &amp; File Drop</h3>
                <span className={`badge ${!clipCfg.paused && node.onlineClipboard ? "positive" : ""}`}>
                  {!node.onlineClipboard
                    ? "Daemon asleep"
                    : clipCfg.paused
                      ? "Paused"
                      : "Live sync"}
                </span>
              </div>

              <Switch
                title="Sync clipboard & copied files"
                description="Copied files land in ~/MacWinShare/Received ready to paste."
                checked={!clipCfg.paused}
                disabled={!ready || busy}
                onChange={(on) =>
                  onToggleMain("clipboard", on, "Clipboard sharing")
                }
              />

              <div className="chip-toggles" role="group" aria-label="Synced content types">
                {(
                  [
                    ["sync_text", "Text", clipCfg.text, FileText],
                    ["sync_images", "Images", clipCfg.images, ImageIcon],
                    ["sync_files", "Files", clipCfg.files, FolderOpen],
                    ["send_enabled", "Send", clipCfg.send, Send],
                    ["receive_enabled", "Receive", clipCfg.receive, Download],
                  ] as const
                ).map(([key, label, active, ChipIcon]) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    disabled={!ready || clipCfg.paused}
                    className={`pill-toggle ${active ? "on" : ""}`}
                    onClick={() =>
                      void onPatchLive(
                        { [key]: !active },
                        `${label} sync ${!active ? "on" : "off"}.`,
                      )
                    }
                  >
                    <ChipIcon size={12} strokeWidth={2} />
                    {label}
                  </button>
                ))}
              </div>

              {status?.lastTransfer && (
                <p className="transfer-line">
                  Last {status.lastTransfer.direction}:{" "}
                  <strong>{status.lastTransfer.what}</strong>
                </p>
              )}
            </div>

            <div className="panel service-card">
              <div className="card-head">
                <span className={`card-icon ${fleetDev?.summary?.nvidia ? "gpu" : ""}`}>
                  {fleetDev?.summary?.nvidia ? (
                    <NvidiaMark size={15} />
                  ) : (
                    <Terminal size={15} strokeWidth={1.9} />
                  )}
                </span>
                <h3>Fleet SSH &amp; GPU Access</h3>
                {fleetDev ? (
                  <span className="badge positive">
                    {fleetDev.summary?.nvidia ? "NVIDIA GPU" : "SSH Ready"}
                  </span>
                ) : (
                  <span className="badge">Not enrolled</span>
                )}
              </div>

              {fleetDev ? (
                <>
                  <div className="mode-row">
                    <span className="mode-label">Control direction</span>
                    <div className="segmented" role="group" aria-label="SSH control mode">
                      <button
                        type="button"
                        disabled={fleetBusy}
                        className={fleetDev.mode === "one-way" ? "active" : ""}
                        onClick={() => void switchFleetMode(fleetDev, "one-way")}
                      >
                        One-Way
                      </button>
                      <button
                        type="button"
                        disabled={fleetBusy}
                        className={
                          fleetDev.mode === "bidirectional" ? "active" : ""
                        }
                        onClick={() =>
                          void switchFleetMode(fleetDev, "bidirectional")
                        }
                      >
                        Bidirectional
                      </button>
                    </div>
                  </div>

                  <div className="card-actions">
                    <button
                      type="button"
                      className="button primary"
                      onClick={() =>
                        void api
                          .fleetOpenSsh(fleetDev.name)
                          .catch((e) => onNotify(errorText(e), true))
                      }
                    >
                      <Terminal size={14} strokeWidth={2} />
                      Open SSH
                    </button>
                    <button
                      type="button"
                      className="button"
                      disabled={fleetBusy}
                      onClick={() => {
                        setFleetBusy(true);
                        void api
                          .fleetRefreshInfo(fleetDev.name)
                          .then(() => {
                            onFleetUpdated();
                            onNotify(`Refreshed hardware info for ${fleetDev.name}.`);
                          })
                          .catch((e) => onNotify(errorText(e), true))
                          .finally(() => setFleetBusy(false));
                      }}
                    >
                      <RefreshCw size={14} strokeWidth={2} />
                      Refresh Info
                    </button>
                    <button
                      type="button"
                      className="button"
                      onClick={() =>
                        void api
                          .fleetWake(fleetDev.name)
                          .then((m) => onNotify(m))
                          .catch((e) => onNotify(errorText(e), true))
                      }
                    >
                      <Power size={14} strokeWidth={2} />
                      Wake PC
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <p className="description">
                    Run the 1-Click setup file once on {node.displayName} for
                    passwordless elevated SSH, desktop runner, and NVIDIA GPU
                    offloading.
                  </p>
                  <div className="card-actions">
                    <button
                      type="button"
                      className="button"
                      onClick={onOpenFleet}
                    >
                      Get 1-Click Setup File
                      <ArrowRight size={14} strokeWidth={2} />
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      </section>
    );
  }

  // Selected: This Device (local Mac / Windows PC / Linux PC)
  const activeDisplayId = inputCfg.display || "";
  return (
    <section className="inspector" aria-label={`Configure ${macName}`}>
      <div className="inspector-header">
        <div className="inspector-title">
          <DeviceThumbnail platform={localPlatform} size="lg" online={ready} />
          <div className="inspector-meta">
            <h2>{macName}</h2>
            <div className="spec-strip">
              <span className="spec-chip">
                <PlatformMark platform={localPlatform} size={12} />
                {isLocalPrimary ? `${localTag} · Primary` : `${localTag} · Secondary`}
              </span>
              <span className="spec-chip">
                {status ? status.header : `Checking OpenMacwin on ${localTag}`}
              </span>
            </div>
          </div>
        </div>
        <div className="inspector-header-actions">
          {!isLocalPrimary ? (
            <button
              type="button"
              className="button primary"
              disabled={!ready || busy}
              onClick={() => onSetPrimary("self")}
            >
              <Sparkles size={13} strokeWidth={2} />
              Make Primary
            </button>
          ) : (
            <span className="badge accent">Primary device</span>
          )}
          <button type="button" className="button" onClick={onOpenSettings}>
            <SettingsIcon size={14} strokeWidth={1.9} />
            Device Settings
          </button>
        </div>
      </div>

      <div className="service-grid">
        <div className="panel service-card">
          <div className="card-head">
            <span className="card-icon">
              <Clipboard size={15} strokeWidth={1.9} />
            </span>
            <h3>Share from {localTag}</h3>
            <span className={`badge ${ready ? "positive" : ""}`}>
              {ready ? "Online" : "Offline"}
            </span>
          </div>
          <Switch
            title="Clipboard"
            description={
              status?.clipboard || "Copy on one device. Paste on another."
            }
            checked={status?.shareClipboard ?? false}
            disabled={!ready || busy}
            onChange={(on) => onToggleMain("clipboard", on, "Clipboard sharing")}
          />
          <Switch
            title="Keyboard & mouse"
            description={
              status?.input ||
              "Move between computers with one keyboard and mouse."
            }
            checked={status?.shareInput ?? false}
            disabled={!ready || busy}
            onChange={(on) =>
              onToggleMain("input", on, "Keyboard and mouse sharing")
            }
          />
        </div>

        <div className="panel service-card">
          <div className="card-head">
            <span className="card-icon">
              <Monitor size={15} strokeWidth={1.9} />
            </span>
            <h3>Primary Monitor</h3>
            <span className="badge">
              {displays.length > 0
                ? `${displays.length} ${displays.length === 1 ? "display" : "displays"}`
                : "Auto"}
            </span>
          </div>
          {displays.length > 0 ? (
            <div className="monitor-picker-list" role="radiogroup" aria-label="Choose primary input monitor">
              {displays.map((d) => {
                const isSelected = activeDisplayId
                  ? activeDisplayId === d.id
                  : d.primary;
                return (
                  <button
                    key={d.id}
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    className={`monitor-option ${isSelected ? "active" : ""}`}
                    disabled={!ready || busy}
                    onClick={() => onSelectDisplay(d.primary && !activeDisplayId ? "" : d.id, d.name)}
                  >
                    <Monitor size={14} strokeWidth={1.9} />
                    <span className="monitor-option-info">
                      <strong>{d.name}</strong>
                      <span className="tabular">
                        {d.width}×{d.height}
                        {d.primary ? " · OS Primary" : ""}
                      </span>
                    </span>
                    {isSelected && <span className="badge accent">Active</span>}
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="description">
              Using this device’s default primary monitor for cursor edge crossing.
            </p>
          )}
          <div className="card-actions">
            <button type="button" className="button" onClick={onOpenFleet}>
              <Network size={14} strokeWidth={1.9} />
              1-Click PC Setup
            </button>
            <button type="button" className="button" onClick={onOpenPairing}>
              <Smartphone size={14} strokeWidth={1.9} />
              Pair a phone
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Fleet & 1-Click Setup Page + Add Device Modal
// ---------------------------------------------------------------------------

function FleetPanel({
  fleet,
  onRefresh,
  onNotify,
}: {
  fleet: FleetOverview | null;
  onRefresh: () => void;
  onNotify: (text: string, error?: boolean) => void;
}) {
  const [building, setBuilding] = useState(false);
  const [busyDev, setBusyDev] = useState<string | null>(null);

  const handleBuild = async (reveal: boolean) => {
    setBuilding(true);
    try {
      await api.fleetBuildOneclick(reveal);
      onRefresh();
      onNotify(
        reveal
          ? "1-Click setup files built and opened in Finder."
          : "1-Click setup files updated in ~/MacWinShare/Fleet.",
      );
    } catch (e) {
      onNotify(errorText(e), true);
    } finally {
      setBuilding(false);
    }
  };

  return (
    <div className="settings-sections">
      <section>
        <div className="section-heading">
          <h2>1-Click Device Installers (No Unzip Needed)</h2>
          <span className="count">One-time Administrator setup</span>
        </div>
        <div className="panel service-card">
          <p className="description">
            Copy a single file onto any Windows 10/11 PC, Linux workstation, or
            other Mac and double-click it once. Choose{" "}
            <strong>One-Way</strong> (Mac → Device) or{" "}
            <strong>Bidirectional</strong> (Mac ↔ Device), approve Administrator
            once, and never get repeated permission prompts again.
          </p>
          {fleet?.oneclickFiles?.length ? (
            <div className="file-pill-list">
              {fleet.oneclickFiles.map((f) => (
                <code key={f} className="file-pill">
                  {f}
                </code>
              ))}
            </div>
          ) : null}
          <div className="card-actions">
            <button
              type="button"
              className="button primary"
              disabled={building}
              onClick={() => void handleBuild(true)}
            >
              <FolderOpen size={14} strokeWidth={2} />
              {building ? "Building…" : "Reveal 1-Click Files in Finder"}
            </button>
            <button
              type="button"
              className="button"
              disabled={building}
              onClick={() => void handleBuild(false)}
            >
              <RefreshCw size={14} strokeWidth={2} />
              Rebuild Files
            </button>
          </div>
          <p className="field-help">
            Folder: <code>{fleet?.oneclickDir || "~/MacWinShare/Fleet"}</code> ·
            Or run <code>./mws fleet enroll</code> for a 1-click Wi-Fi browser
            download page on port <code>45795</code>.
          </p>
        </div>
      </section>

      <section>
        <div className="section-heading">
          <h2>Enrolled Fleet Machines &amp; GPUs</h2>
          <span className="count">
            {fleet ? `${fleet.devices.length} enrolled` : "Loading…"}
          </span>
        </div>
        <div className="panel device-list">
          {!fleet?.devices.length ? (
            <div className="empty-state">
              <Network size={28} strokeWidth={1.6} />
              <h3>No Fleet machines enrolled yet</h3>
              <p>
                Run one of the 1-Click files above on your Windows PC, Linux
                machine, or secondary Mac to unlock SSH, desktop jobs, and NVIDIA
                GPU compute.
              </p>
            </div>
          ) : (
            fleet.devices.map((dev) => {
              const mem = dev.summary?.memMb
                ? `${Math.round(dev.summary.memMb / 1024)} GB RAM`
                : null;
              const gpu = dev.summary?.gpus?.[0] ?? null;
              return (
                <div key={dev.id || dev.name} className="device-row fleet-row">
                  <DeviceThumbnail
                    platform={dev.os}
                    size="md"
                    online
                    nvidia={Boolean(dev.summary?.nvidia)}
                  />
                  <div className="device-info">
                    <strong>
                      {dev.name}{" "}
                      {dev.hostname && dev.hostname.toLowerCase() !== dev.name
                        ? `(${dev.hostname})`
                        : ""}
                    </strong>
                    <span className="description">
                      {dev.summary?.os || dev.os} · {dev.user}@{dev.host || "auto"}
                      {dev.admin ? " · Admin" : ""}
                    </span>
                    <span className="device-capability">
                      {[dev.summary?.cpu, mem, gpu].filter(Boolean).join(" · ") ||
                        "Ready for SSH, file sync & remote desktop commands"}
                    </span>
                  </div>
                  <div className="fleet-controls">
                    <div className="segmented" role="group" aria-label={`Control mode for ${dev.name}`}>
                      <button
                        type="button"
                        disabled={busyDev === dev.name}
                        className={dev.mode === "one-way" ? "active" : ""}
                        onClick={() => {
                          setBusyDev(dev.name);
                          void api
                            .fleetSetMode(dev.name, "one-way")
                            .then(() => {
                              onRefresh();
                              onNotify(`${dev.name} set to One-Way.`);
                            })
                            .catch((e) => onNotify(errorText(e), true))
                            .finally(() => setBusyDev(null));
                        }}
                      >
                        One-Way
                      </button>
                      <button
                        type="button"
                        disabled={busyDev === dev.name}
                        className={dev.mode === "bidirectional" ? "active" : ""}
                        onClick={() => {
                          setBusyDev(dev.name);
                          void api
                            .fleetSetMode(dev.name, "bidirectional")
                            .then(() => {
                              onRefresh();
                              onNotify(`${dev.name} set to Bidirectional.`);
                            })
                            .catch((e) => onNotify(errorText(e), true))
                            .finally(() => setBusyDev(null));
                        }}
                      >
                        Bidirectional
                      </button>
                    </div>
                    <button
                      type="button"
                      className="button"
                      onClick={() =>
                        void api
                          .fleetOpenSsh(dev.name)
                          .catch((e) => onNotify(errorText(e), true))
                      }
                    >
                      <Terminal size={14} strokeWidth={2} />
                      SSH
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </section>
    </div>
  );
}

function AddDeviceModal({
  fleet,
  onClose,
  onPairPhone,
  onOpenFleet,
  onFleetUpdated,
  onNotify,
}: {
  fleet: FleetOverview | null;
  onClose: () => void;
  onPairPhone: () => void;
  onOpenFleet: () => void;
  onFleetUpdated: () => void;
  onNotify: (text: string, error?: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);

  const revealInstallers = async () => {
    setBusy(true);
    try {
      await api.fleetBuildOneclick(true);
      onFleetUpdated();
      onNotify("Opened 1-Click setup files in Finder.");
      onClose();
    } catch (e) {
      onNotify(errorText(e), true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="add-device-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card">
        <div className="modal-head">
          <h2 id="add-device-title">Add a Device to Your Workspace</h2>
          <button
            type="button"
            className="dismiss"
            aria-label="Close dialog"
            onClick={onClose}
          >
            <X size={16} strokeWidth={2} />
          </button>
        </div>
        <p className="description">
          Connect another Windows PC, Linux box, Mac, or Android phone, then drag
          its display around This Mac to choose where your cursor crosses.
        </p>

        <div className="add-options">
          <div className="add-option-card">
            <div className="add-option-top">
              <DeviceThumbnail platform="windows" size="md" online nvidia />
              <div className="add-option-copy">
                <div className="card-head">
                  <h3>Windows PC, Linux, or Another Mac</h3>
                </div>
                <div className="os-badge-row">
                  <span className="os-pill"><WindowsMark size={11} /> Windows</span>
                  <span className="os-pill"><AppleMark size={11} /> macOS</span>
                  <span className="os-pill"><LinuxMark size={11} /> Linux</span>
                </div>
              </div>
            </div>
            <p className="description">
              Copy a single <strong>1-Click Setup</strong> file (
              <code>Connect-Windows-OneWay.cmd</code> or{" "}
              <code>Connect-Windows-Bidirectional.cmd</code>) — asks Admin once,
              no unzipping, unlocks SSH, desktop &amp; NVIDIA GPU.
            </p>
            <div className="card-actions">
              <button
                type="button"
                className="button primary"
                disabled={busy}
                onClick={() => void revealInstallers()}
              >
                <FolderOpen size={14} strokeWidth={2} />
                {busy ? "Preparing…" : "Get 1-Click File in Finder"}
              </button>
              <button type="button" className="button" onClick={onOpenFleet}>
                View All Fleet Options
              </button>
            </div>
            {fleet?.oneclickDir && (
              <span className="field-help">
                Saved in <code>{fleet.oneclickDir}</code>
              </span>
            )}
          </div>

          <div className="add-option-card">
            <div className="add-option-top">
              <DeviceThumbnail platform="android" size="md" online />
              <div className="add-option-copy">
                <div className="card-head">
                  <h3>Android Phone</h3>
                </div>
                <div className="os-badge-row">
                  <span className="os-pill"><AndroidMark size={11} /> Android</span>
                  <span className="os-pill"><QrCode size={11} /> Instant QR</span>
                </div>
              </div>
            </div>
            <p className="description">
              Scan a one-time QR code from the OpenMacwin Android app to share
              your clipboard, screenshots, and files over local Wi-Fi.
            </p>
            <div className="card-actions">
              <button type="button" className="button" onClick={onPairPhone}>
                Show Phone Pairing QR
                <ArrowRight size={14} strokeWidth={2} />
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Phone Pairing & Settings Pages
// ---------------------------------------------------------------------------

function PhoneConnection({
  status,
  statusError,
}: {
  status: Status | null;
  statusError: boolean;
}) {
  const phones =
    !statusError && status?.daemonRunning
      ? status.devices.filter((device) => device.platform === "android")
      : [];
  return (
    <section className="phone-connection" aria-label="Phone connection">
      <div className="section-heading">
        <h2>Your phone</h2>
      </div>
      <div className="panel">
        {phones.length ? (
          phones.map((phone, index) => (
            <div
              className="device-row"
              key={`${phone.name}-${phone.via}-${index}`}
            >
              <DeviceThumbnail platform="android" size="md" online />
              <div className="device-info">
                <strong>{phone.name}</strong>
                <span className="description">
                  Android · Wi-Fi / local network
                </span>
              </div>
              <span className="device-connected">
                <span className="dot live" />
                Paired &amp; connected
              </span>
            </div>
          ))
        ) : (
          <div className="phone-empty">
            <strong>
              {statusError
                ? "Phone status unavailable"
                : !status
                  ? "Checking your phone…"
                  : !status.daemonRunning
                    ? "Sharing is offline"
                    : "No phone connected"}
            </strong>
            <span className="description">
              {statusError
                ? "Waiting for a fresh status from the sharing service."
                : !status
                  ? "Reading the sharing service’s current connections."
                  : !status.daemonRunning
                    ? "Start the sharing service to check your phone connection."
                    : "Open OpenMacwin on your paired phone to reconnect, or scan a code below to pair a phone."}
            </span>
          </div>
        )}
      </div>
    </section>
  );
}

function Pairing({
  settings,
  status,
  statusError,
  onSettings,
}: {
  settings: Settings;
  status: Status | null;
  statusError: boolean;
  onSettings: () => void;
}) {
  const [qr, setQr] = useState<{ link: string; svg: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!qr) return;
    const timer = window.setTimeout(() => setQr(null), QR_SHOWN_MS);
    return () => window.clearTimeout(timer);
  }, [qr]);

  const show = async () => {
    setError(null);
    setLoading(true);
    try {
      setQr(await api.pairingQr());
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <>
      <PhoneConnection status={status} statusError={statusError} />
      <section className="pairing-layout">
        <div className="pairing-instructions">
          <h2>One scan. All connected.</h2>
          <p>
            Connect your Android phone to {settings.deviceName || "this Mac"} to
            share your clipboard and files.
          </p>
          <ol className="steps">
            <li>
              <strong>Open OpenMacwin on your phone</strong>
              <span className="description">
                Use the Android app on the phone you want to pair.
              </span>
            </li>
            <li>
              <strong>Tap Scan QR code</strong>
              <span className="description">
                Point your phone’s camera at the code shown here.
              </span>
            </li>
            <li>
              <strong>You’re ready to share</strong>
              <span className="description">
                The scan sets your pairing code and approves this Mac on local Wi-Fi.
              </span>
            </li>
          </ol>
        </div>
        <div className="pairing-code panel">
          {qr ? (
            <>
              <div
                className="qr"
                dangerouslySetInnerHTML={{ __html: qr.svg }}
              />
              <strong>Scan with OpenMacwin</strong>
              <p className="description">This code hides after two minutes.</p>
              <button
                type="button"
                className="button"
                onClick={() => setQr(null)}
              >
                Hide QR code
              </button>
              <details className="pairing-link">
                <summary>View pairing link</summary>
                <code>{qr.link}</code>
              </details>
            </>
          ) : (
            <>
              <div className="qr-placeholder">
                <QrCode size={58} strokeWidth={1.4} />
              </div>
              <strong>Ready when you are</strong>
              <p className="description">Reveal your code to pair a phone.</p>
              <button
                type="button"
                className="button primary"
                disabled={!settings.hasCode || loading}
                onClick={() => void show()}
              >
                {loading ? "Creating code…" : "Show QR code"}
              </button>
            </>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </div>
      </section>
      {!settings.hasCode && (
        <div className="notice">
          Set a pairing code before connecting a phone.{" "}
          <button
            type="button"
            className="text-button"
            onClick={onSettings}
          >
            Open settings →
          </button>
        </div>
      )}
      <div className="privacy-note">
        <Lock size={16} strokeWidth={1.85} />
        <p>
          Keep your pairing code private.
          <span className="description">
            Anyone who sees it can join your devices and share your clipboard.
          </span>
        </p>
      </div>
    </>
  );
}

function SettingsPanel({
  settings,
  appearance,
  onAppearance,
  change,
  busy,
}: {
  settings: Settings;
  appearance: Appearance;
  onAppearance: (patch: Partial<Appearance>) => void;
  change: Change;
  busy: boolean;
}) {
  const [name, setName] = useState(settings.deviceName);
  const [code, setCode] = useState("");
  useEffect(() => setName(settings.deviceName), [settings.deviceName]);

  return (
    <div className="settings-sections">
      <section>
        <div className="section-heading">
          <h2>Appearance</h2>
        </div>
        <div className="panel settings-panel">
          {isMacPlatform && (
            <div className="appearance-row">
              <div>
                <strong>Window material</strong>
                <span className="description">
                  Mac Glass uses native macOS sidebar vibrancy; Classic uses a
                  flat frame.
                </span>
              </div>
              <div className="segmented" role="group" aria-label="Window style">
                {(
                  [
                    ["glass", "Mac Glass", Sparkles],
                    ["classic", "Classic", Layers],
                  ] as const
                ).map(([id, label, StyleIcon]) => (
                  <button
                    key={id}
                    type="button"
                    className={appearance.style === id ? "active" : ""}
                    onClick={() => onAppearance({ style: id as VisualStyle })}
                  >
                    <StyleIcon size={12} strokeWidth={2} />
                    {label}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="appearance-row">
            <div>
              <strong>Theme</strong>
              <span className="description">
                Match macOS automatically or lock light, dark, or pure black.
              </span>
            </div>
            <div className="segmented" role="group" aria-label="Color theme">
              {(
                [
                  ["system", "System", Monitor],
                  ["light", "Light", Sun],
                  ["dark", "Dark", Moon],
                  ["black", "Black", Moon],
                ] as const
              ).map(([id, label, ThemeIcon]) => (
                <button
                  key={id}
                  type="button"
                  className={appearance.theme === id ? "active" : ""}
                  onClick={() => onAppearance({ theme: id as Theme })}
                >
                  <ThemeIcon size={12} strokeWidth={2} />
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </section>

      <section>
        <div className="section-heading">
          <h2>This Mac</h2>
        </div>
        <div className="panel settings-panel">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void change(() => api.setDeviceName(name), "Device name");
            }}
          >
            <label htmlFor="device-name">Device name</label>
            <p className="description">
              How this Mac appears on your other devices.
            </p>
            <div className="field-row">
              <input
                id="device-name"
                value={name}
                maxLength={64}
                onChange={(e) => setName(e.target.value)}
              />
              <button
                className="button"
                disabled={
                  busy || !name.trim() || name.trim() === settings.deviceName
                }
              >
                Save
              </button>
            </div>
          </form>
          <Switch
            title="Open at login"
            description="Keep the OpenMacwin menu bar icon ready when you sign in."
            checked={settings.autostart}
            disabled={busy}
            onChange={(on) =>
              void change(
                () => api.setAutostart(on).then(() => undefined),
                "Open at login",
              )
            }
          />
        </div>
      </section>

      <section>
        <div className="section-heading">
          <h2>Connection</h2>
          <span className="count">Changes restart sharing</span>
        </div>
        <div className="panel settings-panel">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void change(() => api.setPairingCode(code), "Pairing code").then(
                (ok) => {
                  if (ok) setCode("");
                },
              );
            }}
          >
            <label htmlFor="pairing-code">
              Pairing code
              <span className="inline-status">
                {settings.hasCode ? "Configured" : "Not set"}
              </span>
            </label>
            <p className="description">
              Use the same code on every device you want to connect.
            </p>
            <div className="field-row">
              <input
                id="pairing-code"
                type="password"
                value={code}
                placeholder={
                  settings.hasCode
                    ? "Enter a new code to replace it"
                    : "XXXXX-XXXXX-XXXXX-XXXXX"
                }
                autoComplete="new-password"
                spellCheck={false}
                onChange={(e) => setCode(e.target.value)}
              />
              <button
                className="button"
                disabled={busy || !code.trim()}
              >
                Save
              </button>
            </div>
            <p className="field-help">
              Changing this code disconnects devices using the old one. Update
              those devices or pair your phone again.
            </p>
          </form>
        </div>
      </section>
      <p className="footnote">
        <Lock size={13} strokeWidth={1.9} />
        All clipboard, file, and input traffic stays on your local Wi-Fi, end-to-end encrypted.
      </p>
    </div>
  );
}
