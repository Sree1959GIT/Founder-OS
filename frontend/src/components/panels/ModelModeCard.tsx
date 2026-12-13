import { useState } from "react";

import { ErrorNote, Section } from "@/components/common";
import { Button } from "@/components/ui/button";
import { setModelMode, type SettingsView } from "@/lib/api";

/** B1e item 5 (founder, 12 Dec): the owner's model choice, applied at once with no restart. "Local only" keeps every
 * call on the local model; "Cloud only" goes back to the cloud model (also "switch to the cloud model" by voice). The
 * header follows straight away. */
export function ModelModeCard({ view, onApplied }: { view: SettingsView; onApplied: (fresh: SettingsView) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mode = view.model_mode ?? "local";
  const canCloud = Boolean(view.cloud_possible);

  const choose = async (next: "local" | "cloud") => {
    if (next === mode || busy) return;
    setBusy(true);
    setError(null);
    try {
      onApplied(await setModelMode(next));
      window.dispatchEvent(new Event("founderos:health")); // the header reads the model in use again now
    } catch (err) {
      setError(err instanceof Error ? err.message : "The model could not be changed");
    } finally {
      setBusy(false);
    }
  };

  const option = (value: "local" | "cloud", label: string, disabled: boolean) => (
    <Button
      type="button"
      variant={mode === value ? "default" : "outline"}
      aria-pressed={mode === value}
      disabled={disabled || busy}
      data-testid={`model-mode-${value}`}
      onClick={() => void choose(value)}
      className="h-11 min-w-32 rounded-full"
    >
      {label}
    </Button>
  );

  return (
    <Section title="Model in use">
      <div className="flex flex-col gap-3">
        <div role="group" aria-label="Model in use" className="flex flex-wrap gap-2">
          {option("local", "Local only", false)}
          {option("cloud", "Cloud only", !canCloud)}
        </div>
        <p className="text-[13px] text-muted-foreground" data-testid="model-mode-note">
          {mode === "local"
            ? "Every answer comes from the local model on this computer."
            : "The team and the Advisor use the cloud model. If it hits a limit, the local model answers until it is back."}
        </p>
        {canCloud ? null : (
          <p className="text-xs text-muted-foreground" data-testid="model-mode-needs-key">
            Cloud only needs a key that passed its test, in the list of models above, with Local only switched off there.
          </p>
        )}
        {error ? <ErrorNote>{error}</ErrorNote> : null}
      </div>
    </Section>
  );
}
