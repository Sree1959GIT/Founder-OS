import { useEffect, useRef, useState } from "react";

import { fetchHealth, type HealthResponse } from "@/lib/api";

export type HealthState =
  | { kind: "loading" }
  | { kind: "ready"; data: HealthResponse }
  | { kind: "offline"; message: string };

export const HEALTH_POLL_MS = 15_000;
/** B4-fix1 F10: while the chat model is on its way, or gone, its state is asked for more often. */
export const WAITING_POLL_MS = 3_000;

/** Something about the model is about to change: basic mode, a notice about Strata, or a model that is loading. */
export function waiting(state: HealthState): boolean {
  if (state.kind === "loading") return false;
  if (state.kind === "offline") return true;
  const { mode, notice, local_model: local, dependencies } = state.data;
  const loading = local ? ["off", "loading", "warming_up"].includes(local.state) : false;
  return Boolean(mode || notice || loading) || dependencies.some((d) => d.state === "checking");
}

/** Polls `/api/health`. Never throws: an unreachable backend becomes the `offline` state. */
export function useHealth(pollMs: number = HEALTH_POLL_MS): HealthState {
  const [state, setState] = useState<HealthState>({ kind: "loading" });
  const reload = useRef<() => void>(() => undefined);
  const every = waiting(state) ? Math.min(pollMs, WAITING_POLL_MS) : pollMs;

  useEffect(() => {
    let controller = new AbortController();
    let cancelled = false;

    const load = async () => {
      controller.abort();
      controller = new AbortController();
      try {
        const data = await fetchHealth(controller.signal);
        if (!cancelled) setState({ kind: "ready", data });
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) return;
        setState({ kind: "offline", message: err instanceof Error ? err.message : "Backend not reachable" });
      }
    };

    reload.current = () => void load();
    void load();
    // B1e item 5: a change of model in Settings is in the header at once, not at the next poll
    const now = () => void load();
    window.addEventListener("founderos:health", now);
    return () => {
      cancelled = true;
      window.removeEventListener("founderos:health", now);
      controller.abort();
    };
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => reload.current(), every);
    return () => window.clearInterval(timer);
  }, [every]);

  return state;
}

export type SystemWord = "ok" | "slow" | "offline" | "checking" | "no_model" | "gpu_full";

/**
 * Founder F21: members see one plain status. A required service that is not answering, or anything degraded, is
 * "Slow right now"; an optional service that is off (cloud, GPU) or not reachable (search index) is not a problem.
 */
export function systemWord(health: HealthState): SystemWord {
  if (health.kind === "loading") return "checking";
  if (health.kind === "offline") return "offline";
  if (health.data.mode) return "no_model"; // B4-fix1 F8: as the badge says ("Basic mode · no chat model")
  if (health.data.gpu_warning) return "gpu_full"; // B4-fix3 F29: the reason, before the "slow" it causes
  const deps = health.data.dependencies.filter((d) => d.state !== "checking");
  const bad = deps.some((d) => d.state === "degraded" || (d.required && d.state !== "ok"));
  return bad ? "slow" : "ok";
}

