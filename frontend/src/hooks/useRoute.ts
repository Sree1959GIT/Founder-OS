import { useEffect, useRef, useState } from "react";

export type View = "workspace" | "activity" | "memo" | "data" | "vault" | "settings";

export interface Route {
  view: View;
  path?: string;
}

const VIEWS = new Set<View>(["activity", "memo", "data", "vault", "settings"]);

export function parseHash(hash: string): Route {
  const [location, query] = hash.replace(/^#\/?/, "").split("?");
  const view: View = VIEWS.has(location as View) ? (location as View) : "workspace";
  // M7b: "#/boardroom" opens the Boardroom even before a question (Welcome shows on "#/" until then).
  const path = location === "boardroom" ? "boardroom" : (new URLSearchParams(query ?? "").get("path") ?? undefined);
  return { view, path };
}

/** B3-fix4 B5: the address is Home ("#/", no boardroom) right now, whatever a component's own copy of the hash says
 * (each `useRoute` keeps its own; during a move Home can render once more with the old one). */
export function onHomeNow(): boolean {
  if (typeof window === "undefined") return false;
  const route = parseHash(window.location.hash);
  return route.view === "workspace" && route.path !== "boardroom";
}

/**
 * A page with unsaved changes can hold navigation inside the app: it returns false to stay, and navigates itself
 * later (`leaveTo`) once the founder has chosen Save or Discard. Only one page holds it at a time.
 */
type Guard = (targetHash: string) => boolean;

/** M7b: hash changes made inside this tab since the app loaded, so "Close" goes back only within FounderOS. */
let stepsInApp = 0;
if (typeof window !== "undefined") window.addEventListener("hashchange", () => (stepsInApp += 1));
export const canGoBackInApp = (): boolean => stepsInApp > 0;
let guard: Guard | null = null;

export function setNavigationGuard(next: Guard | null): void {
  guard = next;
}

export function leaveTo(targetHash: string): void {
  guard = null;
  window.location.hash = targetHash;
}

export function useRoute(): Route {
  const [hash, setHash] = useState(() => window.location.hash);
  const current = useRef(hash);
  useEffect(() => {
    const onChange = () => {
      const next = window.location.hash;
      if (guard && next !== current.current && !guard(next)) {
        // Stay: put the address back without another hashchange.
        window.history.replaceState(null, "", current.current || "#/");
        return;
      }
      current.current = next;
      setHash(next);
    };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return parseHash(hash);
}
