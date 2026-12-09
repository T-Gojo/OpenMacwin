// Crisp Lucide UI icons + authentic vector brand/OS marks for MacWinShare.
import type { SVGProps } from "react";
export {
  ArrowDown,
  ArrowLeft,
  ArrowLeftRight,
  ArrowRight,
  ArrowUp,
  Check,
  ChevronRight,
  Clipboard,
  ClipboardCheck,
  Cpu,
  Download,
  FileText,
  FolderOpen,
  Globe,
  HardDrive,
  Image as ImageIcon,
  Keyboard,
  Laptop,
  Layers,
  Lock,
  MemoryStick,
  Mic,
  Monitor,
  MonitorSmartphone,
  Moon,
  MousePointer2,
  Network,
  Palette,
  Pause,
  Plus,
  Power,
  QrCode,
  RefreshCw,
  Send,
  Server,
  Settings as SettingsIcon,
  ShieldCheck,
  SlidersHorizontal,
  Smartphone,
  Sparkles,
  Sun,
  Terminal,
  Wifi,
  X,
  Zap,
} from "lucide-react";

type SvgProps = SVGProps<SVGSVGElement> & { size?: number };

/** MacWin Share A1 brand mark (Dual Bridge · Indigo Sky). */
export function MacWinShareMark({ size = 24, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 1024 1024"
      fill="none"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <defs>
        <linearGradient id="mws-a1-bg" x1="120" y1="90" x2="910" y2="940" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#6D6AF8" />
          <stop offset="52%" stopColor="#4F46E5" />
          <stop offset="100%" stopColor="#0EA5E9" />
        </linearGradient>
        <radialGradient id="mws-a1-glow" cx="30%" cy="18%" r="65%">
          <stop offset="0%" stopColor="#A5B4FC" stopOpacity="0.42" />
          <stop offset="100%" stopColor="#A5B4FC" stopOpacity="0" />
        </radialGradient>
        <linearGradient id="mws-a1-rim" x1="180" y1="100" x2="840" y2="920" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.36" />
          <stop offset="100%" stopColor="#FFFFFF" stopOpacity="0.06" />
        </linearGradient>
      </defs>
      <rect x="44" y="44" width="936" height="936" rx="220" fill="url(#mws-a1-bg)" />
      <rect x="44" y="44" width="936" height="936" rx="220" fill="url(#mws-a1-glow)" />
      <rect x="54" y="54" width="916" height="916" rx="210" stroke="url(#mws-a1-rim)" strokeWidth="18" />
      <rect x="184" y="268" width="346" height="278" rx="58" fill="#FFFFFF" fillOpacity="0.24" stroke="#FFFFFF" strokeOpacity="0.95" strokeWidth="42" />
      <rect x="458" y="390" width="382" height="296" rx="60" fill="#FFFFFF" fillOpacity="0.96" />
      <path d="M392 408H548M548 408L488 348M548 408L488 468" stroke="#312E81" strokeWidth="50" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M570 760H728" stroke="#FFFFFF" strokeOpacity="0.92" strokeWidth="48" strokeLinecap="round" />
    </svg>
  );
}

/** Authentic Windows 11 4-pane logo mark. */
export function WindowsMark({ size = 16, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <rect x="2.5" y="2.5" width="8.7" height="8.7" rx="1.2" />
      <rect x="12.8" y="2.5" width="8.7" height="8.7" rx="1.2" />
      <rect x="2.5" y="12.8" width="8.7" height="8.7" rx="1.2" />
      <rect x="12.8" y="12.8" width="8.7" height="8.7" rx="1.2" />
    </svg>
  );
}

/** Clean Apple-inspired silhouette mark for macOS nodes. */
export function AppleMark({ size = 16, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <path d="M16.365 1.43c0 1.14-.493 2.27-1.177 3.08-.744.9-1.99 1.57-2.987 1.57-.12 0-.23-.02-.3-.03-.01-.06-.04-.22-.04-.39 0-1.15.572-2.27 1.206-2.98.804-.94 2.142-1.64 3.248-1.68.03.13.05.28.05.43zm4.565 15.71c-.03.07-.463 1.58-1.518 3.12-.945 1.34-1.94 2.71-3.43 2.71-1.517 0-1.9-.88-3.63-.88-1.698 0-2.302.91-3.67.91-1.377 0-2.332-1.26-3.428-2.8-1.287-1.82-2.323-4.63-2.323-7.28 0-4.28 2.797-6.55 5.552-6.55 1.448 0 2.675.95 3.6.95.865 0 2.222-1.01 3.902-1.01.613 0 2.886.06 4.374 2.19-.13.09-2.383 1.37-2.383 4.19 0 3.26 2.854 4.42 2.955 4.45z" />
    </svg>
  );
}

/** Authentic Android robot head vector mark. */
export function AndroidMark({ size = 16, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <path d="M17.523 15.341a.93.93 0 1 1 0-1.86.93.93 0 0 1 0 1.86m-11.046 0a.93.93 0 1 1 0-1.86.93.93 0 0 1 0 1.86m11.38-5.61 1.86-3.22a.41.41 0 0 0-.15-.56.41.41 0 0 0-.56.15l-1.88 3.26A11.4 11.4 0 0 0 12 8.2c-1.87 0-3.62.42-5.13 1.16L4.99 6.1a.41.41 0 0 0-.56-.15.41.41 0 0 0-.15.56l1.86 3.22C2.96 11.46.84 14.66.5 18.5h23c-.34-3.84-2.46-7.04-5.64-8.77" />
    </svg>
  );
}

/** Crisp geometric Linux / workstation mark. */
export function LinuxMark({ size = 16, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <rect x="3" y="4" width="18" height="16" rx="3.2" />
      <path d="m7.5 10 3 2.5-3 2.5" />
      <path d="M12.5 15h4" />
    </svg>
  );
}

/** Crisp NVIDIA-inspired GPU spiral/chip mark. */
export function NvidiaMark({ size = 14, className, ...rest }: SvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      <rect x="4" y="4" width="16" height="16" rx="3" />
      <rect x="8.5" y="8.5" width="7" height="7" rx="1.2" fill="currentColor" fillOpacity="0.22" />
      <path d="M9 1.5V4M15 1.5V4M9 20v2.5M15 20v2.5M1.5 9H4M1.5 15H4M20 9h2.5M20 15h2.5" />
    </svg>
  );
}

/** Renders the right vector OS mark for a platform string. */
export function PlatformMark({
  platform,
  size = 15,
  className,
}: {
  platform: string;
  size?: number;
  className?: string;
}) {
  const p = (platform || "").toLowerCase();
  if (p === "windows") return <WindowsMark size={size} className={`os-mark os-windows ${className ?? ""}`} />;
  if (p === "macos" || p === "mac") return <AppleMark size={size} className={`os-mark os-mac ${className ?? ""}`} />;
  if (p === "android") return <AndroidMark size={size} className={`os-mark os-android ${className ?? ""}`} />;
  return <LinuxMark size={size} className={`os-mark os-linux ${className ?? ""}`} />;
}
