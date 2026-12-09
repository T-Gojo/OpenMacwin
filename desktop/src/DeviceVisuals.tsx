// Realistic hardware thumbnails & studio wallpaper lookup for Mac, Windows, Linux, and Android devices.
import wallpaperLinux from "./assets/wallpaper-linux.webp";
import wallpaperMac from "./assets/wallpaper-mac.webp";
import wallpaperPhone from "./assets/wallpaper-phone.webp";
import wallpaperWindows from "./assets/wallpaper-windows.webp";
import { PlatformMark } from "./icons";

export function wallpaperForPlatform(platform: string): string {
  const p = (platform || "").toLowerCase();
  if (p === "macos" || p === "mac") return wallpaperMac;
  if (p === "windows") return wallpaperWindows;
  if (p === "android") return wallpaperPhone;
  return wallpaperLinux;
}

/**
 * Miniature realistic hardware preview (MacBook/Studio Display, Windows 11 monitor,
 * Linux workstation display, or titanium Android smartphone) displaying the OS's
 * studio wallpaper and subtle OS chrome.
 */
export function DeviceThumbnail({
  platform,
  size = "md",
  online = true,
  nvidia = false,
}: {
  platform: string;
  size?: "sm" | "md" | "lg";
  online?: boolean;
  nvidia?: boolean;
}) {
  const p = (platform || "").toLowerCase();
  const isPhone = p === "android";
  const isMac = p === "macos" || p === "mac";
  const isWin = p === "windows";
  const src = wallpaperForPlatform(p);

  if (isPhone) {
    return (
      <div
        className={`hw-thumb hw-phone hw-${size} ${online ? "is-online" : ""}`}
        aria-hidden="true"
      >
        <div className="hw-phone-chassis">
          <div className="hw-phone-screen">
            <img src={src} alt="" className="hw-wallpaper" draggable={false} />
            <span className="hw-phone-camera" />
            <span className="hw-phone-os-badge">
              <PlatformMark platform="android" size={size === "lg" ? 13 : 10} />
            </span>
            <span className="hw-phone-pill" />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className={`hw-thumb hw-display hw-${size} ${isMac ? "is-mac" : isWin ? "is-win" : "is-linux"} ${online ? "is-online" : ""}`}
      aria-hidden="true"
    >
      <div className="hw-bezel">
        <div className="hw-screen">
          <img src={src} alt="" className="hw-wallpaper" draggable={false} />
          <span className="hw-screen-glare" />
          {isMac && (
            <>
              <span className="hw-mac-menubar">
                <span className="hw-mac-notch" />
              </span>
              <span className="hw-mac-dock" />
            </>
          )}
          {isWin && (
            <span className="hw-win-taskbar">
              <span className="hw-win-dots" />
            </span>
          )}
          {!isMac && !isWin && <span className="hw-linux-topbar" />}
          <span className="hw-os-chip">
            <PlatformMark platform={p} size={size === "lg" ? 12 : 10} />
          </span>
          {nvidia && <span className="hw-gpu-dot" title="NVIDIA GPU" />}
        </div>
      </div>
      {isMac ? (
        <div className="hw-laptop-base" />
      ) : (
        <div className="hw-monitor-stand">
          <span className="hw-stand-neck" />
          <span className="hw-stand-foot" />
        </div>
      )}
    </div>
  );
}
