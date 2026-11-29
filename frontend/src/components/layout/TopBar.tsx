import { Database, Home, Moon, Settings, Sun } from "lucide-react";

import { SystemStatus } from "@/components/HealthBadge";
import { Logo } from "@/components/Logo";
import { PrivacyBadge } from "@/components/PrivacyBadge";
import { VoiceDock } from "@/components/chat/VoiceControls";
import type { HealthState } from "@/hooks/useHealth";
import type { Route } from "@/hooks/useRoute";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";

/** Founder F31: Home is the Welcome page (also the logo); Workspace is the Boardroom. */
const LINKS: { key: string; href: string; label: string; active: (r: Route) => boolean }[] = [
  { key: "home", href: "#/", label: "Home", active: (r) => r.view === "workspace" && r.path !== "boardroom" },
  { key: "workspace", href: "#/boardroom", label: "Workspace", active: (r) => r.view === "workspace" && r.path === "boardroom" },
  { key: "activity", href: "#/activity", label: "Activity", active: (r) => r.view === "activity" },
  { key: "memo", href: "#/memo", label: "Decisions", active: (r) => r.view === "memo" },
  { key: "data", href: "#/data", label: "Data", active: (r) => r.view === "data" },
  { key: "vault", href: "#/vault", label: "Vault", active: (r) => r.view === "vault" },
];

/** Founder F30: Light (cream) or Dark (navy) for the whole app, kept per viewer. */
function ThemeToggle() {
  const { theme, toggle } = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={`Switch to the ${next} theme`}
      title={`Switch to the ${next} theme`}
      className="inline-flex h-11 w-11 items-center justify-center rounded-md border border-border-strong bg-card text-foreground hover:bg-accent"
      data-testid="theme-toggle"
      data-theme-now={theme}
    >
      {theme === "dark" ? <Sun aria-hidden="true" className="h-4 w-4" /> : <Moon aria-hidden="true" className="h-4 w-4" />}
    </button>
  );
}

export function TopBar({ health, route }: { health: HealthState; route: Route }) {
  const workspace = health.kind === "ready" ? health.data.workspace_id : "default";
  return (
    <header className="glass-header print-hide sticky top-0 z-30 flex min-h-[61px] flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 text-foreground md:static md:px-6 md:py-2.5">
      <a href="#/" aria-label="FounderOS: go to Home" className="rounded-md hover:no-underline" data-testid="logo-home">
        <Logo />
      </a>
      <div className="hidden items-center gap-2 rounded-md border border-border-strong bg-card px-3 py-1.5 md:flex">
        <span className="text-xs text-muted-foreground">Workspace</span>
        <span className="font-semibold">{workspace}</span>
      </div>
      <nav aria-label="Main" className="order-last -mx-4 flex w-[calc(100%+32px)] items-center gap-1 overflow-x-auto px-4 md:order-none md:mx-0 md:w-auto md:flex-wrap md:overflow-visible md:px-0">
        {LINKS.map((link) => {
          const current = link.active(route);
          return (
            <a
              key={link.key}
              href={link.href}
              aria-current={current ? "page" : undefined}
              className={cn(
                "inline-flex h-11 shrink-0 items-center rounded-md px-2.5 text-[13px] hover:bg-accent hover:no-underline md:h-9",
                current ? "bg-accent font-medium text-foreground" : "text-muted-foreground",
              )}
            >
              {link.key === "home" ? <Home aria-hidden="true" className="mr-1.5 h-3.5 w-3.5" /> : null}
              {link.key === "data" ? <Database aria-hidden="true" className="mr-1.5 h-3.5 w-3.5" /> : null}
              {link.label}
            </a>
          );
        })}
      </nav>
      <div className="flex-1" />
      {/* Founder F33: voice's status is docked here on pages without the LIVE bar; nothing floats over content. */}
      {route.view !== "workspace" ? <VoiceDock /> : null}
      <PrivacyBadge health={health} />
      <div className="hidden md:contents">
        <SystemStatus health={health} />
      </div>
      <ThemeToggle />
      <a
        href="#/settings"
        aria-label="Settings"
        aria-current={route.view === "settings" ? "page" : undefined}
        className="inline-flex h-11 w-11 items-center justify-center rounded-md border border-border-strong bg-card text-foreground hover:bg-accent"
      >
        <Settings aria-hidden="true" className="h-4 w-4" />
      </a>
    </header>
  );
}
