import { ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ErrorNote, Pill, Section } from "@/components/common";
import { HealthBadge } from "@/components/HealthBadge";
import { useHealth } from "@/hooks/useHealth";
import { ModelListCard } from "@/components/panels/ModelListCard";
import { ModelModeCard } from "@/components/panels/ModelModeCard";
import { AgentVoices, MusicSwitch, YouCard } from "@/components/panels/YouCard";
import { Button } from "@/components/ui/button";
import { leaveTo, setNavigationGuard } from "@/hooks/useRoute";
import { fetchSettings, putSettings, type SettingsView } from "@/lib/api";
import { CURRENCIES, moneyText } from "@/lib/currency";
import { useLite } from "@/lib/lite";

/** B3-fix2 item 23: a value saved here that differs from .env says so (the .env value no longer applies). */
function Overrides({ view, name }: { view: SettingsView; name: keyof SettingsView }) {
  const overrides = view.overrides ?? {};
  if (!(name in overrides)) return null;
  const env = overrides[name];
  return (
    <p className="text-xs text-muted-foreground" data-testid={`override-${name}`}>
      set in Settings (overrides .env{env === null || env === undefined ? "" : `: ${String(env)}`})
    </p>
  );
}

const selectClass = "h-10 rounded-lg border border-border-strong bg-background px-2 text-sm disabled:opacity-60";

function NumberField({
  id,
  label,
  value,
  min,
  max,
  step,
  onCommit,
}: {
  id: string;
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  onCommit: (value: number) => void;
}) {
  const [text, setText] = useState(String(value));
  useEffect(() => setText(String(value)), [value]);
  return (
    <div className="flex items-center justify-between gap-3">
      <label htmlFor={id} className="text-[13px]">
        {label}
      </label>
      <input
        id={id}
        type="number"
        min={min}
        max={max}
        step={step}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => {
          const parsed = Number(text);
          if (Number.isFinite(parsed) && parsed >= min && parsed <= max && parsed !== value) onCommit(parsed);
          else setText(String(value));
        }}
        className="num h-10 w-28 rounded-lg border border-border-strong bg-background px-2 text-right text-sm"
      />
    </div>
  );
}

/** The settings a founder edits. Nothing here is applied, cloud included, until Save (founder review 36). */
const EDITABLE = [
  "cloud_allowed",
  "deep_provider",
  "agent_models",
  "cloud_monthly_cap_usd",
  "team_approval",
  "max_local_agents",
  "max_cloud_agents",
  "member_currency",
] as const;
type Editable = Pick<SettingsView, (typeof EDITABLE)[number]>;

function changedSettings(saved: SettingsView, draft: SettingsView): Partial<Editable> {
  const out: Record<string, unknown> = {};
  EDITABLE.forEach((key) => {
    if (JSON.stringify(saved[key]) !== JSON.stringify(draft[key])) out[key] = draft[key];
  });
  return out as Partial<Editable>;
}

/** Facts the AI model card changes on the server: never an edit of this page (founder F4). */
function cardFields(fresh: SettingsView): Partial<SettingsView> {
  return {
    spend: fresh.spend,
    ai_model: fresh.ai_model,
    cloud_usable: fresh.cloud_usable,
    fx: fresh.fx,
    model_mode: fresh.model_mode,
    cloud_possible: fresh.cloud_possible,
  };
}

function providerWord(p: { name: string; configured: boolean }, fromCard: boolean): string {
  if (p.name === "ollama") return "local";
  if (p.configured) return "key set";
  return fromCard ? "no .env key" : "no key"; // founder F6: the card's key is shown in its own pill
}

/** Founder F6: "Default" says which model that is when the AI model card chose one. */
function defaultWord(locked: boolean, aiModel: string | undefined): string {
  if (locked) return "This PC";
  return aiModel ? `Default: ${aiModel}` : "Default";
}

export function SettingsPanel() {
  const [saved, setSaved] = useState<SettingsView | null>(null);
  const [view, setView] = useState<SettingsView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [savedNote, setSavedNote] = useState(false);
  const [leaving, setLeaving] = useState<string | null>(null);

  useEffect(() => {
    fetchSettings()
      .then((v) => {
        setSaved(v);
        setView(v);
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Settings could not be read"));
  }, []);

  const pending = saved && view ? changedSettings(saved, view) : {};
  const dirty = Object.keys(pending).length > 0;
  const savedRef = useRef(saved);
  savedRef.current = saved;
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;

  // Leaving with unsaved changes asks first: another page in the app gets Save / Discard / Stay. Closing or
  // reloading the tab gets the browser's own "Leave site?" prompt: a browser allows no other buttons there.
  useEffect(() => {
    setNavigationGuard((target) => {
      if (!dirtyRef.current) return true;
      setLeaving(target);
      return false;
    });
    const onUnload = (e: BeforeUnloadEvent) => {
      if (!dirtyRef.current) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onUnload);
    return () => {
      setNavigationGuard(null);
      window.removeEventListener("beforeunload", onUnload);
    };
  }, []);

  const change = (update: Partial<SettingsView>) => {
    setSavedNote(false);
    setView((v) => (v ? { ...v, ...update } : v));
  };

  const save = useCallback(async (): Promise<boolean> => {
    if (!saved || !view) return false;
    setError(null);
    try {
      const fresh = await putSettings(changedSettings(saved, view));
      setSaved(fresh);
      setView(fresh);
      setSavedNote(true);
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "The settings were not saved");
      return false;
    }
  }, [saved, view]);

  // The AI model card acts at once: a verified key turns cloud on, so the page re-reads that without touching edits.
  const refreshCloud = useCallback(() => {
    fetchSettings()
      .then((fresh) => {
        // A pending (unsaved) edit of "Allow cloud agents" is kept; otherwise the draft follows the server.
        const before = savedRef.current;
        setView((v) => {
          if (!v) return fresh;
          const edited = before !== null && v.cloud_allowed !== before.cloud_allowed;
          return { ...v, ...cardFields(fresh), cloud_allowed: edited ? v.cloud_allowed : fresh.cloud_allowed };
        });
        // Founder F4/F6: what the card changed on the server follows on both sides, so it never shows as an edit.
        setSaved((s) => (s ? { ...s, ...cardFields(fresh), cloud_allowed: fresh.cloud_allowed } : fresh));
      })
      .catch(() => undefined);
  }, []);

  const applyMode = useCallback((fresh: SettingsView) => {
    const mode = { model_mode: fresh.model_mode, cloud_possible: fresh.cloud_possible, ai_model: fresh.ai_model };
    setView((v) => (v ? { ...v, ...mode } : fresh));
    setSaved((v) => (v ? { ...v, ...mode } : fresh));
  }, []);

  const discard = () => {
    setView(saved);
    setSavedNote(false);
  };

  if (!view) {
    return <main className="flex-1 px-6 py-5">{error ? <ErrorNote>{error}</ErrorNote> : null}</main>;
  }

  const configured = view.providers.filter((p) => p.configured);
  const spent = view.spend.spent_usd;
  // Founder F12: the member's currency (USD when today's rate is missing). The cap is stored in USD.
  const fx = view.fx ?? { asked: "USD", currency: "USD", symbol: "$", rate: 1, as_of: null, source: "" };
  const capShown = Math.round(view.cloud_monthly_cap_usd * fx.rate * 100) / 100;
  const aiModel = view.ai_model ?? null;
  // Founder F4: only a passing, saved key may turn cloud on (turning it off is always allowed).
  const canAllow = view.cloud_allowed || view.cloud_usable !== false;
  let spentText = "n/a";
  if (spent !== undefined) {
    spentText =
      fx.currency === "USD" ? `$${spent.toFixed(2)}` : `${moneyText(spent, fx.symbol, fx.rate)} ($${spent.toFixed(2)})`;
  }
  const setRoute = (type: string, value: string) => {
    const others = Object.entries(view.agent_models).filter(([key]) => key !== type);
    change({ agent_models: Object.fromEntries(value ? [...others, [type, value]] : others) });
  };

  return (
    <main className="flex min-w-0 flex-1 flex-col gap-4 px-6 py-5">
      <h1 className="display text-[34px] leading-tight">Settings</h1>
      {error ? <ErrorNote>{error}</ErrorNote> : null}
      {dirty ? (
        <div
          className="sticky top-2 z-30 flex flex-wrap items-center gap-2 rounded-xl border border-attention-border bg-attention p-3 text-[13px]"
          data-testid="unsaved"
          role="status"
        >
          <span className="flex-1 font-medium">You have unsaved changes. Nothing changes until you save.</span>
          <Button onClick={() => void save()}>Save</Button>
          <Button variant="outline" onClick={discard}>
            Discard
          </Button>
        </div>
      ) : savedNote ? (
        <p className="text-[13px] text-ok" role="status">
          Saved.
        </p>
      ) : null}
      {leaving !== null ? (
        <div role="alertdialog" aria-label="Save your changes?" className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4">
          <div className="flex w-full max-w-sm flex-col gap-3 rounded-2xl border border-border-strong bg-panel p-4">
            <p className="text-[15px] font-semibold">Save your changes?</p>
            <p className="text-[13px] text-muted-foreground">Your settings have changes that are not saved yet.</p>
            <div className="flex flex-wrap gap-2">
              <Button
                onClick={() => {
                  const target = leaving;
                  void save().then((ok) => {
                    setLeaving(null);
                    if (ok) leaveTo(target);
                  });
                }}
              >
                Save
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  const target = leaving;
                  discard();
                  setLeaving(null);
                  leaveTo(target);
                }}
              >
                Discard
              </Button>
              <Button variant="ghost" onClick={() => setLeaving(null)}>
                Stay
              </Button>
            </div>
          </div>
        </div>
      ) : null}
      <section className="flex items-start gap-2.5 rounded-2xl border border-ok/40 bg-ok/10 p-4" data-testid="privacy-note">
        <ShieldCheck aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-ok" />
        <p className="text-[13px] leading-relaxed text-foreground">{view.privacy_note}</p>
      </section>

      <YouCard />

      {/* M7h-lite (founder, 8 Dec): the list of models, tried in order, Local last */}
      <ModelListCard onChanged={refreshCloud} />

      {/* B1e item 5: Local only / Cloud only, applied at once; never an edit of this page */}
      <ModelModeCard view={view} onApplied={applyMode} />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section title="Cloud">
          <div className="flex flex-col gap-3">
            <label className="flex min-h-10 items-center justify-between gap-3 text-[13px]">
              Allow cloud agents
              <input
                type="checkbox"
                checked={view.cloud_allowed}
                disabled={!canAllow}
                data-testid="cloud-allowed"
                onChange={(e) => change({ cloud_allowed: e.target.checked })}
                className="h-5 w-5 accent-signal disabled:opacity-50"
              />
            </label>
            {canAllow ? null : (
              <p className="text-xs text-muted-foreground" data-testid="cloud-needs-key">
                Test and save a key in the AI model card above first: only a key that passed its test can turn cloud on.
              </p>
            )}
            {aiModel ? (
              <p className="text-[13px]" data-testid="cloud-in-use">
                Deep-work agents use <span className="font-medium">{aiModel.text}</span>.
              </p>
            ) : null}
            <div className="flex items-center justify-between gap-3">
              <label htmlFor="deep-provider" className="text-[13px]">
                Deep-work provider (.env keys; the AI model card above wins once you choose there)
              </label>
              <select
                id="deep-provider"
                className={selectClass}
                value={view.deep_provider}
                onChange={(e) => change({ deep_provider: e.target.value })}
              >
                {view.providers.map((p) => (
                  <option key={p.name} value={p.name} disabled={!p.configured}>
                    {p.name}
                    {p.configured ? "" : " (no key)"}
                  </option>
                ))}
              </select>
            </div>
            <ul className="flex flex-wrap gap-1.5" aria-label="Providers">
              {aiModel ? (
                <li>
                  <Pill tone="ok">{aiModel.text}</Pill>
                </li>
              ) : null}
              {view.providers.map((p) => (
                <li key={p.name}>
                  <Pill tone={p.configured ? "ok" : "neutral"}>
                    {p.name}: {providerWord(p, aiModel !== null)}
                  </Pill>
                </li>
              ))}
            </ul>
            <div className="flex items-center justify-between gap-3">
              <label htmlFor="member-currency" className="text-[13px]">
                Currency
              </label>
              <select
                id="member-currency"
                className={selectClass}
                value={view.member_currency || fx.asked}
                onChange={(e) => change({ member_currency: e.target.value })}
              >
                {CURRENCIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <NumberField
              id="cost-cap"
              label={`Monthly cost cap (${fx.currency})`}
              value={capShown}
              min={0}
              max={100_000 * fx.rate}
              step={1}
              onCommit={(v) => change({ cloud_monthly_cap_usd: Math.round((v / fx.rate) * 1e6) / 1e6 })}
            />
            <Overrides view={view} name="cloud_monthly_cap_usd" />
            <p className="text-xs text-muted-foreground" data-testid="month-spend">
              Spent this month: <span className="num">{spentText}</span>. Over the cap, cloud agents fall back to local.
              {fx.asked === fx.currency ? "" : ` No ${fx.asked} rate today, so amounts are in US dollars.`}
              {fx.as_of ? ` Rate of ${fx.as_of}.` : ""}
            </p>
          </div>
        </Section>

        <Section title="Team">
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-3">
              <label htmlFor="team-approval" className="text-[13px]">
                Ask before a team runs
              </label>
              <select
                id="team-approval"
                className={selectClass}
                value={view.team_approval}
                onChange={(e) => change({ team_approval: e.target.value as SettingsView["team_approval"] })}
              >
                <option value="always">Always</option>
                <option value="cloud_only">Only when cloud is used</option>
                <option value="never">Never</option>
              </select>
            </div>
            <Overrides view={view} name="team_approval" />
            <NumberField
              id="local-slots"
              label="Local agents at once"
              value={view.max_local_agents}
              min={1}
              max={16}
              step={1}
              onCommit={(v) => change({ max_local_agents: v })}
            />
            <Overrides view={view} name="max_local_agents" />
            {view.cloud_allowed ? (
              <NumberField
                id="cloud-slots"
                label="Cloud agents at once"
                value={view.max_cloud_agents}
                min={1}
                max={32}
                step={1}
                onCommit={(v) => change({ max_cloud_agents: v })}
              />
            ) : null}
            {view.cloud_allowed ? <Overrides view={view} name="max_cloud_agents" /> : null}
          </div>
        </Section>
      </div>

      <Section title="Provider per agent">
        <ul className="grid grid-cols-1 gap-2 lg:grid-cols-2" data-testid="agent-routes">
          {view.agents.map((agent) => {
            const current = view.agent_models[agent.type] ?? "";
            const locked = agent.privacy === "local";
            const custom = current && !view.providers.some((p) => p.name === current);
            return (
              <li key={agent.type} className="flex items-center gap-3 rounded-lg border border-border bg-background p-2.5">
                <div className="min-w-0 flex-1">
                  <label htmlFor={`route-${agent.type}`} className="block truncate text-[13px] font-medium">
                    {agent.title}
                  </label>
                  <p className="truncate text-xs text-muted-foreground" title={agent.job}>
                    {agent.job}
                  </p>
                </div>
                {locked ? <Pill tone="ok">Local only</Pill> : null}
                <select
                  id={`route-${agent.type}`}
                  className={`${selectClass} w-40`}
                  disabled={locked}
                  value={locked ? "" : current}
                  onChange={(e) => setRoute(agent.type, e.target.value)}
                >
                  <option value="">{defaultWord(locked, aiModel?.text)}</option>
                  {custom ? <option value={current}>{current}</option> : null}
                  {configured.map((p) => (
                    <option key={p.name} value={p.name}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </li>
            );
          })}
        </ul>
      </Section>

      <SystemSection />

      <LiteSection />

      <footer className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border pt-3 text-xs text-muted-foreground" data-testid="settings-footer">
        <span>
          Rates by{" "}
          <a href="https://www.exchangerate-api.com" target="_blank" rel="noreferrer">
            Exchange Rate API
          </a>
        </span>
      </footer>
    </main>
  );
}

/** M7b: Lite mode (no blur, no motion). Automatic on reduced motion, a slow device or a chat model on this PC; here it
 *  can be set by hand. */
function LiteSection() {
  const { choice, active, setChoice } = useLite();
  return (
    <Section title="Look & voice">
      <fieldset className="flex flex-col gap-2" data-testid="lite-mode">
        <legend className="mb-1 text-[13px]">Lite mode: no blur or animation, for older PCs and phones</legend>
        <div className="flex flex-wrap gap-2">
          {(["auto", "on", "off"] as const).map((c) => (
            <label key={c} className="inline-flex min-h-[44px] cursor-pointer items-center gap-2 rounded-lg border border-border-strong bg-background px-3 text-[13px]">
              <input type="radio" name="lite" value={c} checked={choice === c} onChange={() => setChoice(c)} />
              {c === "auto" ? "Automatic" : c === "on" ? "On" : "Off"}
            </label>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">
          {active ? "Lite mode is on." : "Lite mode is off."} Automatic turns it on while the AI model runs on this PC, because
          both use the same graphics card.
        </p>
      </fieldset>
      <div className="mt-4">
        <MusicSwitch />
      </div>
      <div className="mt-4">
        <AgentVoices />
      </div>
    </Section>
  );
}

/** Founder F21: the services behind the top bar's one status line, for whoever looks after this PC. */
function SystemSection() {
  const health = useHealth();
  return (
    <Section title="System">
      <div className="flex flex-col gap-2" data-testid="system-details">
        <p className="text-[13px] text-muted-foreground">
          The top bar shows one line for members. These are the services behind it.
        </p>
        <HealthBadge health={health} />
      </div>
    </Section>
  );
}
