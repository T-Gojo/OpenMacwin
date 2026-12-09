import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import type {
  Device,
  DisplayPlacement,
  FleetDevice,
  InputConfig,
  ScreenEdge,
} from "./api";
import { wallpaperForPlatform } from "./DeviceVisuals";
import {
  Clipboard,
  MousePointer2,
  NvidiaMark,
  PlatformMark,
  Plus,
  Terminal,
} from "./icons";

export function localPlatformLabel(platform: string): string {
  const p = (platform || "").toLowerCase();
  if (p === "windows") return "This PC";
  if (p === "linux") return "This Linux";
  if (p === "android") return "This Phone";
  return "This Mac";
}

export interface WorkspaceNode {
  /** Stable selection & layout key */
  key: string;
  /** Value sent as `input_target` when driving this computer */
  targetKey: string;
  displayName: string;
  platform: "windows" | "macos" | "linux" | "android" | string;
  host: string;
  onlineClipboard: boolean;
  via: "lan" | "fleet";
  controllable: boolean;
  screen: [number, number] | null;
  fleet: FleetDevice | null;
}

const EDGE_LABELS: Record<ScreenEdge, string> = {
  left: "Left edge",
  right: "Right edge",
  top: "Top edge",
  bottom: "Bottom edge",
};

function cleanHostBase(name: string): string {
  return name
    .split(" (")[0]
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "");
}

function cleanDeviceDisplayName(raw: string): string {
  const withoutOs = raw.replace(/\s+\((Windows|Linux|Mac|macOS)\)$/i, "").trim();
  const paren = withoutOs.match(/^(.*?)\s+\(([^)]+)\)$/);
  if (paren) {
    const [, main, brand] = paren;
    if (main.toLowerCase().includes(brand.toLowerCase())) {
      return main.trim();
    }
  }
  return withoutOs;
}

export function buildWorkspaceNodes(
  liveDevices: Device[],
  fleetDevices: FleetDevice[],
): WorkspaceNode[] {
  const matchedFleet = new Set<string>();
  const nodes: WorkspaceNode[] = [];

  for (const d of liveDevices) {
    const base = cleanHostBase(d.name);
    const fleetMatch =
      fleetDevices.find(
        (f) =>
          (d.host && f.host && d.host === f.host) ||
          (base && (f.name === base || cleanHostBase(f.hostname) === base)),
      ) ?? null;
    if (fleetMatch) matchedFleet.add(fleetMatch.name);
    const key = d.id || fleetMatch?.id || base || d.name;
    nodes.push({
      key,
      targetKey: d.id || d.name,
      displayName: cleanDeviceDisplayName(d.name),
      platform: (d.platform || fleetMatch?.os || "windows").toLowerCase(),
      host: d.host || fleetMatch?.host || "",
      onlineClipboard: true,
      via: "lan",
      controllable: d.controllable,
      screen: d.screen ?? null,
      fleet: fleetMatch,
    });
  }

  for (const f of fleetDevices) {
    if (matchedFleet.has(f.name)) continue;
    nodes.push({
      key: f.id || f.name,
      targetKey: f.hostname || f.name,
      displayName: f.hostname || f.name,
      platform: (f.os || "windows").toLowerCase(),
      host: f.host || "",
      onlineClipboard: false,
      via: "fleet",
      controllable: false,
      screen: null,
      fleet: f,
    });
  }

  return nodes;
}

function tileDimensions(node: WorkspaceNode, scale: number): { w: number; h: number } {
  if (node.platform === "android") {
    return { w: Math.round(64 * scale), h: Math.round(126 * scale) };
  }
  if (node.screen && node.screen[0] > 0 && node.screen[1] > 0) {
    const ratio = Math.min(2.2, Math.max(1.3, node.screen[0] / node.screen[1]));
    const h = Math.round(100 * scale);
    return { w: Math.round(h * ratio), h };
  }
  return { w: Math.round(160 * scale), h: Math.round(100 * scale) };
}

function computeTilePosition(
  cx: number,
  cy: number,
  macW: number,
  macH: number,
  tileW: number,
  tileH: number,
  placement: DisplayPlacement,
  gap: number,
): { x: number; y: number } {
  const off = Math.max(-0.65, Math.min(0.65, placement.offset || 0));
  switch (placement.edge) {
    case "left":
      return {
        x: cx - macW / 2 - gap - tileW / 2,
        y: cy + off * (macH * 0.72),
      };
    case "right":
      return {
        x: cx + macW / 2 + gap + tileW / 2,
        y: cy + off * (macH * 0.72),
      };
    case "top":
      return {
        x: cx + off * (macW * 0.78),
        y: cy - macH / 2 - gap - tileH / 2,
      };
    case "bottom":
      return {
        x: cx + off * (macW * 0.78),
        y: cy + macH / 2 + gap + tileH / 2,
      };
  }
}

function nearestPlacement(
  px: number,
  py: number,
  cx: number,
  cy: number,
  macW: number,
  macH: number,
): DisplayPlacement {
  const nx = (px - cx) / Math.max(1, macW * 0.8);
  const ny = (py - cy) / Math.max(1, macH * 0.8);
  if (Math.abs(nx) >= Math.abs(ny)) {
    const edge: ScreenEdge = nx < 0 ? "left" : "right";
    const offset = Math.max(-0.6, Math.min(0.6, (py - cy) / Math.max(1, macH * 0.75)));
    return { edge, offset: Math.round(offset * 100) / 100 };
  }
  const edge: ScreenEdge = ny < 0 ? "top" : "bottom";
  const offset = Math.max(-0.6, Math.min(0.6, (px - cx) / Math.max(1, macW * 0.8)));
  return { edge, offset: Math.round(offset * 100) / 100 };
}

interface Props {
  macName: string;
  localPlatform: string;
  localDeviceId: string;
  primaryDeviceId: string;
  daemonRunning: boolean;
  shareClipboard: boolean;
  inputConfig: InputConfig;
  nodes: WorkspaceNode[];
  layout: Record<string, DisplayPlacement>;
  selectedKey: string;
  onSelect: (key: string) => void;
  onSetPrimary: (targetId: string) => void;
  onArrange: (
    node: WorkspaceNode,
    placement: DisplayPlacement,
    nextLayout: Record<string, DisplayPlacement>,
  ) => void;
  onAddDevice: () => void;
}

export function DisplayStage({
  macName,
  localPlatform,
  localDeviceId,
  primaryDeviceId,
  daemonRunning,
  shareClipboard,
  inputConfig,
  nodes,
  layout,
  selectedKey,
  onSelect,
  onSetPrimary,
  onArrange,
  onAddDevice,
}: Props) {
  const stageRef = useRef<HTMLDivElement>(null);
  const [stageWidth, setStageWidth] = useState(680);
  interface DragState {
    key: string;
    node: WorkspaceNode;
    pointerId: number;
    startX: number;
    startY: number;
    origCenterX: number;
    origCenterY: number;
    curCenterX: number;
    curCenterY: number;
    moved: boolean;
    preview: DisplayPlacement;
  }
  const [drag, setDrag] = useState<DragState | null>(null);
  const dragRef = useRef<DragState | null>(null);
  const justDraggedRef = useRef(false);

  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w && w > 120) setStageWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const scale = Math.max(0.54, Math.min(1, (stageWidth - 24) / 670));
  const stageHeight = Math.round(Math.max(292, Math.min(416, 404 * scale + 32)));
  const cx = stageWidth / 2;
  const cy = stageHeight / 2;
  const macW = Math.round(170 * scale);
  const macH = Math.round(108 * scale);
  const snapGap = Math.round(18 * scale);

  const normLocalPlatform = (localPlatform || "macos").toLowerCase();
  const localTag = localPlatformLabel(normLocalPlatform);
  const localDisplayTitle = macName || localTag;

  // Determine whether a remote peer is currently selected as Primary, or This Device.
  const remotePrimaryNode = useMemo(() => {
    const pid = (primaryDeviceId || "").trim();
    if (!pid || pid === "self" || pid === "__mac__" || pid === localDeviceId) {
      return null;
    }
    return (
      nodes.find(
        (n) =>
          n.key === pid ||
          n.targetKey === pid ||
          n.displayName.toLowerCase() === pid.toLowerCase(),
      ) ?? null
    );
  }, [nodes, primaryDeviceId, localDeviceId]);

  const localIsPrimary = remotePrimaryNode === null;
  const centerSelectKey = remotePrimaryNode ? remotePrimaryNode.key : "__mac__";
  const centerPlatform = remotePrimaryNode ? remotePrimaryNode.platform : normLocalPlatform;
  const centerTitle = remotePrimaryNode ? remotePrimaryNode.displayName : localDisplayTitle;
  const centerTag = remotePrimaryNode
    ? remotePrimaryNode.platform === "windows"
      ? "Windows · Primary"
      : remotePrimaryNode.platform === "macos"
        ? "Mac · Primary"
        : remotePrimaryNode.platform === "android"
          ? "Android · Primary"
          : "Linux · Primary"
    : `${localTag} · Primary`;

  // Orbiting nodes: when a remote device is Primary, This Device joins the orbiting displays!
  const localAsOrbitNode = useMemo<WorkspaceNode>(
    () => ({
      key: "__mac__",
      targetKey: localDeviceId || "__mac__",
      displayName: localDisplayTitle,
      platform: normLocalPlatform,
      host: "This device",
      onlineClipboard: daemonRunning,
      via: "lan",
      controllable: true,
      screen: null,
      fleet: null,
    }),
    [localDeviceId, localDisplayTitle, normLocalPlatform, daemonRunning],
  );

  const orbitNodes = useMemo<WorkspaceNode[]>(() => {
    if (!remotePrimaryNode) return nodes;
    return [
      localAsOrbitNode,
      ...nodes.filter((n) => n.key !== remotePrimaryNode.key),
    ];
  }, [nodes, remotePrimaryNode, localAsOrbitNode]);

  // Active target resolution: which orbiting node currently owns cursor crossing?
  const activeCursorNode = useMemo(() => {
    const controllable = orbitNodes.filter((n) => n.controllable);
    if (!controllable.length) {
      return orbitNodes.find((n) => n.platform !== "android") ?? null;
    }
    if (inputConfig.targetId) {
      const byId = controllable.find((n) => n.key === inputConfig.targetId || n.targetKey === inputConfig.targetId);
      if (byId) return byId;
    }
    if (inputConfig.target) {
      const byName = controllable.find(
        (n) => cleanHostBase(n.displayName) === cleanHostBase(inputConfig.target || ""),
      );
      if (byName) return byName;
    }
    return controllable[0];
  }, [orbitNodes, inputConfig.target, inputConfig.targetId]);

  const resolvedPlacements = useMemo(() => {
    const map: Record<string, DisplayPlacement> = {};
    const edgeCounts: Record<ScreenEdge, number> = { left: 0, right: 0, top: 0, bottom: 0 };
    const fallbackOrder: ScreenEdge[] = ["left", "right", "top", "bottom"];

    for (const node of orbitNodes) {
      const saved = layout[node.key] || layout[node.displayName];
      const isActiveCursor = Boolean(
        localIsPrimary && activeCursorNode && node.key === activeCursorNode.key && node.platform !== "android",
      );
      if (saved && saved.edge in edgeCounts) {
        const alignedEdge: ScreenEdge =
          isActiveCursor && inputConfig.edge ? inputConfig.edge : saved.edge;
        map[node.key] = { edge: alignedEdge, offset: saved.offset ?? 0 };
        edgeCounts[alignedEdge] += 1;
        continue;
      }
      if (isActiveCursor) {
        const e = inputConfig.edge || "left";
        map[node.key] = { edge: e, offset: 0 };
        edgeCounts[e] += 1;
      } else if (node.platform === "android") {
        const count = edgeCounts.bottom;
        map[node.key] = { edge: "bottom", offset: count === 0 ? 0.38 : -0.38 };
        edgeCounts.bottom += 1;
      } else {
        const freeEdge =
          fallbackOrder.find((e) => edgeCounts[e] === 0) ?? "right";
        const idx = edgeCounts[freeEdge];
        map[node.key] = {
          edge: freeEdge,
          offset: idx === 0 ? 0 : idx % 2 === 1 ? 0.36 : -0.36,
        };
        edgeCounts[freeEdge] += 1;
      }
    }
    return map;
  }, [orbitNodes, layout, activeCursorNode, inputConfig.edge, localIsPrimary]);

  const commitPlacement = useCallback(
    (node: WorkspaceNode, placement: DisplayPlacement) => {
      const nextLayout: Record<string, DisplayPlacement> = {
        ...resolvedPlacements,
        [node.key]: placement,
      };
      onArrange(node, placement, nextLayout);
    },
    [resolvedPlacements, onArrange],
  );

  const commitPlacementRef = useRef(commitPlacement);
  commitPlacementRef.current = commitPlacement;
  const geomRef = useRef({ cx, cy, macW, macH });
  geomRef.current = { cx, cy, macW, macH };
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  useEffect(() => {
    const onWinMove = (e: PointerEvent) => {
      const cur = dragRef.current;
      if (!cur || e.pointerId !== cur.pointerId) return;
      const dx = e.clientX - cur.startX;
      const dy = e.clientY - cur.startY;
      const moved = cur.moved || Math.hypot(dx, dy) > 4;
      const curCenterX = cur.origCenterX + dx;
      const curCenterY = cur.origCenterY + dy;
      const g = geomRef.current;
      const preview = nearestPlacement(curCenterX, curCenterY, g.cx, g.cy, g.macW, g.macH);
      const next: DragState = { ...cur, curCenterX, curCenterY, moved, preview };
      dragRef.current = next;
      setDrag(next);
    };

    const finishDrag = (e: PointerEvent, cancelled: boolean) => {
      const cur = dragRef.current;
      if (!cur || e.pointerId !== cur.pointerId) return;
      dragRef.current = null;
      setDrag(null);
      onSelectRef.current(cur.node.key);
      if (!cancelled) {
        const dx = e.clientX - cur.startX;
        const dy = e.clientY - cur.startY;
        const moved = cur.moved || Math.hypot(dx, dy) > 4;
        if (moved) {
          justDraggedRef.current = true;
          window.setTimeout(() => {
            justDraggedRef.current = false;
          }, 120);
          const g = geomRef.current;
          const finalPreview = nearestPlacement(
            cur.origCenterX + dx,
            cur.origCenterY + dy,
            g.cx,
            g.cy,
            g.macW,
            g.macH,
          );
          commitPlacementRef.current(cur.node, finalPreview);
        }
      }
    };

    const onWinUp = (e: PointerEvent) => finishDrag(e, false);
    const onWinCancel = (e: PointerEvent) => finishDrag(e, true);

    window.addEventListener("pointermove", onWinMove);
    window.addEventListener("pointerup", onWinUp);
    window.addEventListener("pointercancel", onWinCancel);
    return () => {
      window.removeEventListener("pointermove", onWinMove);
      window.removeEventListener("pointerup", onWinUp);
      window.removeEventListener("pointercancel", onWinCancel);
    };
  }, []);

  const onTilePointerDown = (
    e: ReactPointerEvent<HTMLButtonElement>,
    node: WorkspaceNode,
    center: { x: number; y: number },
    current: DisplayPlacement,
  ) => {
    if (e.button !== 0) return;
    e.preventDefault();
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Window listeners still track the drag cleanly.
    }
    const next: DragState = {
      key: node.key,
      node,
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      origCenterX: center.x,
      origCenterY: center.y,
      curCenterX: center.x,
      curCenterY: center.y,
      moved: false,
      preview: current,
    };
    dragRef.current = next;
    setDrag(next);
  };

  const onTileKeyDown = (
    e: ReactKeyboardEvent<HTMLButtonElement>,
    node: WorkspaceNode,
  ) => {
    const keyMap: Record<string, ScreenEdge | undefined> = {
      ArrowLeft: "left",
      ArrowRight: "right",
      ArrowUp: "top",
      ArrowDown: "bottom",
    };
    const targetEdge = keyMap[e.key];
    if (!targetEdge) return;
    e.preventDefault();
    onSelect(node.key);
    commitPlacement(node, { edge: targetEdge, offset: 0 });
  };

  // Compute every armed crossing edge (supports simultaneous PC + Android phone control).
  const armedEdges = useMemo<ScreenEdge[]>(() => {
    if (drag?.moved) return [drag.preview.edge];
    if (!localIsPrimary || !inputConfig.enabled) return [];
    const set = new Set<ScreenEdge>();
    for (const node of orbitNodes) {
      if (node.controllable) {
        const pl = resolvedPlacements[node.key];
        if (pl?.edge) set.add(pl.edge);
      }
    }
    if (set.size === 0 && activeCursorNode) {
      set.add(inputConfig.edge);
    }
    return Array.from(set);
  }, [drag, localIsPrimary, inputConfig.enabled, inputConfig.edge, orbitNodes, resolvedPlacements, activeCursorNode]);

  const highlightedEdge: ScreenEdge | null = armedEdges[0] ?? null;

  const armedSummary = useMemo(() => {
    if (!localIsPrimary && remotePrimaryNode) {
      return `Primary: ${remotePrimaryNode.displayName} (this device accepts control)`;
    }
    if (!inputConfig.enabled) return null;
    const pairs = orbitNodes
      .filter((n) => n.controllable)
      .map((n) => {
        const e = resolvedPlacements[n.key]?.edge ?? inputConfig.edge;
        return `${e} → ${n.displayName}`;
      });
    if (pairs.length > 0) return pairs.join("  ·  ");
    if (activeCursorNode) {
      return `${EDGE_LABELS[inputConfig.edge]} → ${activeCursorNode.displayName}`;
    }
    return null;
  }, [localIsPrimary, remotePrimaryNode, inputConfig.enabled, inputConfig.edge, orbitNodes, resolvedPlacements, activeCursorNode]);

  const isControlling = inputConfig.state === "controlling";

  return (
    <section className="stage-card" aria-label="Interactive display arrangement">
      <div className="stage-header">
        <div className="stage-status-pill">
          <span
            className={`dot ${
              isControlling
                ? "controlling"
                : daemonRunning && (nodes.length > 0 || inputConfig.enabled)
                  ? "live"
                  : ""
            }`}
          />
          <span>
            {drag?.moved
              ? `Drop to snap to ${EDGE_LABELS[drag.preview.edge].toLowerCase()}`
              : armedSummary
                ? armedSummary
                : nodes.length > 0
                  ? `Drag any display around ${centerTitle} to arrange`
                  : "No external displays connected yet"}
          </span>
        </div>
        <div className="stage-actions">
          {nodes.length > 0 && (
            <label className="stage-primary-picker" title="Choose which device is Primary">
              <span>Primary</span>
              <select
                aria-label="Primary device"
                value={remotePrimaryNode ? remotePrimaryNode.key : "self"}
                onChange={(e) => onSetPrimary(e.target.value)}
              >
                <option value="self">{localDisplayTitle} ({localTag})</option>
                {nodes.map((n) => (
                  <option key={n.key} value={n.targetKey}>
                    {n.displayName} ({n.platform})
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className="button primary stage-add-btn"
            onClick={onAddDevice}
          >
            <Plus size={14} strokeWidth={2.2} />
            Add Device
          </button>
        </div>
      </div>

      <div
        ref={stageRef}
        className="display-canvas"
        style={{ height: `${stageHeight}px` }}
      >
        <div className="canvas-grid" aria-hidden="true" />
        <div className="canvas-spotlight" aria-hidden="true" />

        {/* Snap preview ghost while dragging */}
        {drag?.moved && (() => {
          const draggedNode = orbitNodes.find((n) => n.key === drag.key);
          if (!draggedNode) return null;
          const dim = tileDimensions(draggedNode, scale);
          const ghostPos = computeTilePosition(
            cx,
            cy,
            macW,
            macH,
            dim.w,
            dim.h,
            drag.preview,
            snapGap,
          );
          return (
            <div
              className="snap-ghost"
              aria-hidden="true"
              style={{
                width: `${dim.w}px`,
                height: `${dim.h}px`,
                left: `${ghostPos.x - dim.w / 2}px`,
                top: `${ghostPos.y - dim.h / 2}px`,
              }}
            >
              <span>{EDGE_LABELS[drag.preview.edge]}</span>
            </div>
          );
        })()}

        {/* Center anchor: Current Primary Device (any OS) */}
        <button
          type="button"
          className={`monitor-tile mac-anchor ${
            selectedKey === centerSelectKey ? "selected" : ""
          } ${highlightedEdge ? `edge-${highlightedEdge}` : ""} ${
            isControlling ? "is-controlling" : ""
          }`}
          style={{
            width: `${macW}px`,
            height: `${macH}px`,
            left: `${cx - macW / 2}px`,
            top: `${cy - macH / 2}px`,
          }}
          aria-pressed={selectedKey === centerSelectKey}
          onClick={() => onSelect(centerSelectKey)}
        >
          <span className="tile-frame" aria-hidden="true">
            <img
              src={wallpaperForPlatform(centerPlatform)}
              alt=""
              className="tile-wallpaper"
              draggable={false}
            />
            <span className="tile-scrim mac-scrim" />
            {centerPlatform === "windows" ? (
              <span className="win-taskbar">
                <span className="win-taskbar-pills" />
              </span>
            ) : centerPlatform === "linux" ? (
              <span className="linux-topbar" />
            ) : centerPlatform === "android" ? (
              <>
                <span className="phone-camera-dot" />
                <span className="phone-gesture-bar" />
              </>
            ) : (
              <>
                <span className="monitor-menubar">
                  <span className="monitor-notch" />
                </span>
                <span className="monitor-dock" />
              </>
            )}
          </span>
          <span className="tile-content">
            <span className="peer-top-bar mac-top-bar">
              <PlatformMark platform={centerPlatform} size={11} />
              <span className="peer-os-tag">{centerTag}</span>
            </span>
            <span className="monitor-title">{centerTitle}</span>
            <span className="monitor-badges">
              <span className={`mini-pill ${shareClipboard ? "on" : ""}`}>
                <Clipboard size={9} strokeWidth={2.2} />
                Clip
              </span>
              <span className={`mini-pill ${localIsPrimary ? (inputConfig.enabled ? "on" : "") : "accent"}`}>
                <MousePointer2 size={9} strokeWidth={2.2} />
                {localIsPrimary ? "Primary" : "Driving"}
              </span>
            </span>
          </span>
          {centerPlatform === "macos" ? (
            <span className="tile-laptop-chin" aria-hidden="true" />
          ) : (
            <span className="tile-stand" aria-hidden="true" />
          )}
          {armedEdges.map((edge) => (
            <span
              key={edge}
              className={`crossing-seam seam-${edge} ${
                isControlling && (!inputConfig.activeEdge || inputConfig.activeEdge === edge)
                  ? "controlling"
                  : ""
              }`}
              aria-hidden="true"
            />
          ))}
        </button>

        {/* Empty-state ghost invite if no devices exist yet */}
        {nodes.length === 0 && (
          <button
            type="button"
            className="ghost-add-tile"
            style={{
              width: `${Math.round(138 * scale)}px`,
              height: `${Math.round(88 * scale)}px`,
              left: `${cx - macW / 2 - snapGap - Math.round(138 * scale)}px`,
              top: `${cy - Math.round(44 * scale)}px`,
            }}
            onClick={onAddDevice}
          >
            <strong>+ Add PC or Phone</strong>
            <span>1-Click setup or QR</span>
          </button>
        )}

        {/* Connected & Fleet Device Tiles (orbiting the Primary device) */}
        {orbitNodes.map((node) => {
          const placement = resolvedPlacements[node.key] ?? {
            edge: "left",
            offset: 0,
          };
          const dim = tileDimensions(node, scale);
          const snapped = computeTilePosition(
            cx,
            cy,
            macW,
            macH,
            dim.w,
            dim.h,
            placement,
            snapGap,
          );
          const isDragging = drag?.key === node.key && drag.moved;
          const posX = isDragging ? drag.curCenterX : snapped.x;
          const posY = isDragging ? drag.curCenterY : snapped.y;
          const isSelected = selectedKey === node.key;
          const isPhone = node.platform === "android";
          const isCursorTarget =
            inputConfig.enabled &&
            (node.controllable ||
              (!isPhone && activeCursorNode?.key === node.key));

          return (
            <button
              key={node.key}
              type="button"
              className={`monitor-tile peer-tile ${
                isPhone ? "phone-tile" : ""
              } ${isSelected ? "selected" : ""} ${
                isDragging ? "dragging" : ""
              } ${isCursorTarget ? "cursor-target" : ""} ${
                node.onlineClipboard ? "is-live" : "is-fleet-only"
              }`}
              style={{
                width: `${dim.w}px`,
                height: `${dim.h}px`,
                left: `${posX - dim.w / 2}px`,
                top: `${posY - dim.h / 2}px`,
              }}
              draggable={false}
              aria-pressed={isSelected}
              aria-label={`${node.displayName} (${node.platform}), positioned at ${EDGE_LABELS[placement.edge]}. Use arrow keys or drag to move.`}
              onDragStart={(e) => e.preventDefault()}
              onClick={() => {
                if (justDraggedRef.current) return;
                onSelect(node.key);
              }}
              onPointerDown={(e) => onTilePointerDown(e, node, snapped, placement)}
              onKeyDown={(e) => onTileKeyDown(e, node)}
            >
              <span className="tile-frame" aria-hidden="true">
                <img
                  src={wallpaperForPlatform(node.platform)}
                  alt=""
                  className="tile-wallpaper"
                  draggable={false}
                />
                <span className={`tile-scrim ${isPhone ? "phone-scrim" : "peer-scrim"}`} />
                {isPhone ? (
                  <>
                    <span className="phone-camera-dot" />
                    <span className="phone-gesture-bar" />
                  </>
                ) : node.platform === "windows" ? (
                  <span className="win-taskbar">
                    <span className="win-taskbar-pills" />
                  </span>
                ) : node.platform === "macos" ? (
                  <>
                    <span className="monitor-menubar" />
                    <span className="monitor-dock" />
                  </>
                ) : (
                  <span className="linux-topbar" />
                )}
              </span>

              <span className="tile-content">
                <span className="peer-top-bar">
                  <span
                    className={`dot ${
                      node.onlineClipboard ? "live" : node.fleet ? "fleet" : ""
                    }`}
                  />
                  <PlatformMark platform={node.platform} size={isPhone ? 11 : 10} />
                  {!isPhone && (
                    <span className="peer-os-tag">
                      {node.platform === "windows"
                        ? "Windows"
                        : node.platform === "macos"
                          ? "Mac"
                          : "Linux"}
                    </span>
                  )}
                </span>
                <span className="monitor-title">{node.displayName}</span>
                <span className="monitor-sub">
                  {isPhone
                    ? node.controllable
                      ? node.fleet
                        ? "Cursor · Shell"
                        : "Cursor"
                      : node.fleet
                        ? "Shell"
                        : "Wi-Fi"
                    : node.screen
                      ? `${node.screen[0]}×${node.screen[1]}`
                      : node.host || "Paired"}
                </span>
                {!isPhone && (
                  <span className="monitor-badges">
                    {isCursorTarget && (
                      <span className="mini-pill accent">
                        <MousePointer2 size={9} strokeWidth={2.2} />
                        Cursor
                      </span>
                    )}
                    {node.onlineClipboard && shareClipboard && (
                      <span className="mini-pill on">
                        <Clipboard size={9} strokeWidth={2.2} />
                        Clip
                      </span>
                    )}
                    {node.fleet && (
                      <span className="mini-pill ssh">
                        <Terminal size={9} strokeWidth={2.2} />
                        {node.fleet.mode === "bidirectional" ? "SSH ⇄" : "SSH →"}
                      </span>
                    )}
                    {node.fleet?.summary?.nvidia && (
                      <span className="mini-pill gpu">
                        <NvidiaMark size={9} />
                        GPU
                      </span>
                    )}
                  </span>
                )}
              </span>
              {!isPhone && <span className="tile-stand" aria-hidden="true" />}
            </button>
          );
        })}
      </div>

      {/* Quick device selector strip beneath stage */}
      <div className="stage-device-strip" role="tablist" aria-label="Select device to configure">
        <button
          type="button"
          role="tab"
          aria-selected={selectedKey === "__mac__"}
          className={`device-chip ${selectedKey === "__mac__" ? "selected" : ""}`}
          onClick={() => onSelect("__mac__")}
        >
          <span className={`dot ${daemonRunning ? "live" : ""}`} />
          <PlatformMark platform={normLocalPlatform} size={11} />
          <span>{localDisplayTitle}</span>
          {localIsPrimary && <span className="chip-edge chip-primary">Primary</span>}
        </button>
        {nodes.map((node) => {
          const isNodePrimary = remotePrimaryNode?.key === node.key;
          return (
            <button
              key={node.key}
              type="button"
              role="tab"
              aria-selected={selectedKey === node.key}
              className={`device-chip ${selectedKey === node.key ? "selected" : ""}`}
              onClick={() => onSelect(node.key)}
            >
              <span
                className={`dot ${
                  node.onlineClipboard ? "live" : node.fleet ? "fleet" : ""
                }`}
              />
              <PlatformMark platform={node.platform} size={11} />
              <span>{node.displayName}</span>
              <span className={`chip-edge ${isNodePrimary ? "chip-primary" : ""}`}>
                {isNodePrimary ? "Primary" : resolvedPlacements[node.key]?.edge ?? "left"}
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}
