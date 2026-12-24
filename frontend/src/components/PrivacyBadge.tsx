import { Cloud, Lock } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { HealthState } from "@/hooks/useHealth";

/** "Local only" unless Settings allow cloud for deep-work agents (PRD R2). */
export function PrivacyBadge({ health }: { health: HealthState }) {
  if (health.kind !== "ready") {
    // Never claim a privacy state we have not confirmed with the backend.
    return <Badge variant="muted">Privacy status unknown</Badge>;
  }
  if (health.data.mode) {
    // B4b (design 7.6): no chat model answers. Said in words, not by colour alone.
    return (
      <Badge variant="signal" title="She can still show numbers, past decisions and open threads." data-testid="basic-mode">
        <Lock aria-hidden="true" className="h-3 w-3" />
        {health.data.mode}
      </Badge>
    );
  }
  const cloud = health.data.dependencies.find((d) => d.name === "cloud");
  const cloudAllowed = cloud?.info["cloud_allowed"] === true;
  // Allowed but with no key, nothing can leave this PC: the badge says so, as the health strip does.
  const usable = cloud?.info["cloud_usable"] !== false;
  const local = health.data.local_model;
  if (local && (!cloudAllowed || !usable)) {
    // B4a: Strata: "Local · Qwen4", or "Local · warming up" until its probes say it is ready.
    const ready = local.state === "ready";
    return (
      <Badge variant={ready ? "ok" : "signal"} title={local.detail} data-testid="local-model" data-state={local.state}>
        <Lock aria-hidden="true" className="h-3 w-3" />
        {local.text}
      </Badge>
    );
  }
  if (!cloudAllowed || !usable) {
    return (
      <Badge variant="ok">
        <Lock aria-hidden="true" className="h-3 w-3" />
        {cloudAllowed ? "Local only · no cloud key" : "Local only"}
      </Badge>
    );
  }
  // Founder F6: the verified AI model card choice is what the deep-work agents use: say which.
  // F142: while the cloud rows are only cooling, the model in use is named ("Qwen for now · Groq back at 14:05").
  const aiModel = cloud?.info["ai_model"] as
    | { text?: string; cooling?: boolean }
    | null
    | undefined;
  const text = aiModel?.text
    ? aiModel.cooling
      ? aiModel.text
      : `Cloud: ${aiModel.text}`
    : `${local?.text ?? "Local"} · cloud on approval`;
  return (
    <Badge variant="signal" data-testid="privacy-cloud">
      <Cloud aria-hidden="true" className="h-3 w-3" />
      {text}
    </Badge>
  );
}
