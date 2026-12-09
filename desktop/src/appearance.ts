// Mac Glass + Classic appearance & System / Light / Dark / Black theme state.
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

export type Theme = "system" | "light" | "dark" | "black";
export type VisualStyle = "glass" | "classic";

export interface Appearance {
  theme: Theme;
  style: VisualStyle;
}

const STORAGE_KEY = "mws-appearance";
const VIBRANCY_KEY = "mws-vibrancy";

export const isMacPlatform =
  typeof navigator !== "undefined" &&
  (/Mac|iPod|iPhone|iPad/i.test(navigator.platform || "") ||
    /Mac OS X/i.test(navigator.userAgent || ""));

const DEFAULTS: Appearance = {
  theme: "system",
  style: isMacPlatform ? "glass" : "classic",
};

function readAppearance(): Appearance {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? { ...DEFAULTS, ...JSON.parse(raw) } : DEFAULTS;
  } catch {
    return DEFAULTS;
  }
}

function writeAppearance(next: Appearance) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Ignore restricted storage contexts.
  }
}

export function bootAppearance() {
  const initial = readAppearance();
  const root = document.documentElement;
  root.dataset.theme = initial.theme;
  root.dataset.style = isMacPlatform ? initial.style : "classic";
  try {
    if (
      isMacPlatform &&
      initial.style === "glass" &&
      "__TAURI_INTERNALS__" in window &&
      localStorage.getItem(VIBRANCY_KEY) === "1"
    ) {
      root.dataset.vibrancy = "on";
    }
  } catch {
    // Wait for set_window_glass response.
  }
}

const darkMedia = () => window.matchMedia("(prefers-color-scheme: dark)");

export function useAppearance() {
  const [appearance, setAppearance] = useState<Appearance>(readAppearance);
  const [systemDark, setSystemDark] = useState(() => darkMedia().matches);

  useEffect(() => {
    const q = darkMedia();
    const onChange = () => setSystemDark(q.matches);
    q.addEventListener("change", onChange);
    return () => q.removeEventListener("change", onChange);
  }, []);

  const style: VisualStyle = isMacPlatform ? appearance.style : "classic";
  const darkSetting: boolean | null =
    appearance.theme === "system" ? null : appearance.theme !== "light";

  useEffect(() => {
    document.documentElement.dataset.theme = appearance.theme;
  }, [appearance.theme]);

  useEffect(() => {
    const root = document.documentElement;
    root.dataset.style = style;
    const hasTauri = isMacPlatform && "__TAURI_INTERNALS__" in window;
    let cancelled = false;
    const applyVibrancy = (on: boolean) => {
      if (cancelled) return;
      if (on) root.dataset.vibrancy = "on";
      else delete root.dataset.vibrancy;
      try {
        localStorage.setItem(VIBRANCY_KEY, on ? "1" : "0");
      } catch {
        // Ignore storage failure.
      }
    };
    if (!hasTauri) {
      applyVibrancy(false);
    } else {
      api
        .setWindowGlass(style === "glass", darkSetting)
        .then(applyVibrancy)
        .catch(() => applyVibrancy(false));
    }
    return () => {
      cancelled = true;
    };
  }, [style, darkSetting]);

  const updateAppearance = useCallback((patch: Partial<Appearance>) => {
    setAppearance((cur) => {
      const next = { ...cur, ...patch };
      writeAppearance(next);
      return next;
    });
  }, []);

  const isDark =
    appearance.theme === "dark" ||
    appearance.theme === "black" ||
    (appearance.theme === "system" && systemDark);

  return { appearance, updateAppearance, isDark, style };
}
