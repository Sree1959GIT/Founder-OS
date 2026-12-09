import {
  ArrowDown,
  ArrowUp,
  GripVertical,
  KeyRound,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";

import { ErrorNote } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  addModel,
  deleteModel,
  fetchModelList,
  orderModels,
  setModelEnabled,
  setModelOptions,
  setRowModel,
  testModelRow,
  type ModelListView,
  type ModelRowView,
} from "@/lib/api";
import { providerOfKey } from "@/lib/modelKeys";
import { cn } from "@/lib/utils";

const inputClass =
  "h-10 w-full rounded-lg border border-border-strong bg-background px-2 text-sm disabled:opacity-60 placeholder:text-muted-foreground";

/** CSS masking (not a password field), so browsers never offer to save the key (founder F2). */
function cssMaskWorks(): boolean {
  if (typeof CSS === "undefined" || typeof CSS.supports !== "function")
    return true;
  return CSS.supports("-webkit-text-security", "disc");
}

const STATUS_CLASS: Record<ModelRowView["status"], string> = {
  ready: "border-ok/50 bg-ok/10 text-ok",
  cooling: "border-attention-border bg-attention text-foreground",
  failed: "border-danger/50 bg-danger/10 text-danger",
  off: "border-border-strong text-muted-foreground",
  pending: "border-attention-border bg-attention text-foreground",
};

function hhmm(stamp: number): string {
  const when = new Date(stamp * 1000);
  const hh = String(when.getHours()).padStart(2, "0");
  const mm = String(when.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

/** "Cooling until 14:05" in the member's own clock (the server sends when, as a timestamp). F154: a 429 says what
 * it is, "Rate limited · back at 14:05", never "provider busy". */
function statusText(row: ModelRowView): string {
  // F154 (fix round 9): a used-up free tier says so ("Free-tier limit reached · back at 14:05", or "… until the
  // provider resets it"), never "busy"; the server words it, with the reset time only where the provider gave one.
  if (row.limited && row.status_text.startsWith("Free-tier limit reached")) return row.status_text;
  if (row.limited && row.back_at) return `Rate limited · back at ${hhmm(row.back_at)}`;
  if (row.status === "cooling" && row.cooling_until) {
    return `Cooling until ${hhmm(row.cooling_until)}`;
  }
  return row.status_text;
}

/**
 * Settings → AI model (M7h-lite, founder 8 Dec). "Add a model" tests the key first and adds only a valid one. The
 * table below is tried top first; Local (Qwen on our server) is always the last row and cannot be moved or deleted.
 * On a rate limit, quota, timeout or error the next row answers at once and that row cools down.
 */
export function ModelListCard({ onChanged }: { onChanged?: () => void }) {
  const [view, setView] = useState<ModelListView | null>(null);
  const [preset, setPreset] = useState("groq");
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [added, setAdded] = useState<string | null>(null);
  const [switched, setSwitched] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const [masked] = useState(cssMaskWorks);

  useEffect(() => {
    fetchModelList()
      .then(setView)
      .catch(() => setFailure("The AI model list could not be loaded."));
  }, []);

  // F151: while a row is "not checked yet", the list is read again every minute, so its "last tried hh:mm" and a
  // row that turned Ready (or "Key failed: …") show without a refresh.
  const anyPending = view?.rows.some((r) => r.status === "pending") ?? false;
  useEffect(() => {
    if (!anyPending) return;
    const timer = window.setInterval(() => {
      fetchModelList()
        .then(setView)
        .catch(() => undefined);
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [anyPending]);

  if (!view) {
    return (
      <section
        data-testid="model-list"
        className="rounded-2xl border border-border p-4"
      >
        <h2 className="text-[15px] font-semibold">AI model</h2>
        {failure ? (
          <ErrorNote>{failure}</ErrorNote>
        ) : (
          <p className="text-xs text-muted-foreground">Loading…</p>
        )}
      </section>
    );
  }

  const provider =
    view.providers.find((p) => p.id === preset) ?? view.providers[0];
  const changed = (next: ModelListView) => {
    setView(next);
    onChanged?.();
  };
  const act = async (call: () => Promise<ModelListView>) => {
    setFailure(null);
    try {
      changed(await call());
    } catch {
      setFailure("That change could not be saved. Try again.");
    }
  };

  const runTest = async (id: string) => {
    setTesting(id);
    setFailure(null);
    try {
      changed(await testModelRow(id));
    } catch {
      setFailure("The test could not run. Try again.");
    } finally {
      setTesting(null);
    }
  };

  const add = async () => {
    if (!apiKey.trim() || busy) return;
    setBusy(true);
    setFailure(null);
    setAdded(null);
    setHint(null);
    try {
      const result = await addModel({
        preset,
        model,
        base_url: baseUrl,
        api_key: apiKey.trim(),
      });
      setApiKey(""); // never kept in the page, passed or not
      setSwitched(null); // the server's own line says it, when it switched
      if (result.ok) {
        setAdded(result.message);
        setHint(result.hint ?? null);
        setModel("");
        changed(result.view);
      } else {
        setFailure(result.message ?? "The key did not pass its test.");
        setView(result.view);
      }
    } catch {
      setFailure("The key could not be tested. Try again in a minute.");
    } finally {
      setBusy(false);
    }
  };

  // F139: pasting a key picks its provider. F143: the model is left to the server, which picks a current chat model
  // from the provider's live list on Add (never a name written in the app). Other OpenAI-compatible is never
  // switched (such servers often take "sk-" keys).
  const pasted = (value: string) => {
    setApiKey(value);
    const found = providerOfKey(view.key_shapes, value);
    const target = view.providers.find((p) => p.id === found);
    if (!target || preset === "custom") return;
    if (target.id !== preset) {
      setPreset(target.id);
      setModel("");
      setSwitched(
        `This looks like a ${target.label} key, so I've switched to ${target.label}`,
      );
    }
  };

  const ids = view.rows.map((r) => r.id);
  const move = (id: string, to: number) => {
    const from = ids.indexOf(id);
    if (from < 0 || to < 0 || to >= ids.length || from === to) return;
    const next = [...ids];
    next.splice(from, 1);
    next.splice(to, 0, id);
    void act(() => orderModels(next));
  };

  return (
    <section
      data-testid="model-list"
      className="rounded-2xl border border-border bg-card p-4"
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-[15px] font-semibold">AI model</h2>
        <label className="flex items-center gap-2 text-[13px]">
          <input
            type="checkbox"
            data-testid="local-only"
            checked={view.local_only}
            disabled={!view.rows.length}
            onChange={(e) =>
              void act(() => setModelOptions({ local_only: e.target.checked }))
            }
          />
          Local only
        </label>
      </div>
      <p className="mb-3 text-xs text-muted-foreground">
        Every model call tries the list from the top. If a model hits a rate
        limit, runs out of quota, times out or fails, the next one answers at
        once and that one rests until its limit resets. Local always comes last.
        The privacy filter still applies. Keys are encrypted and never shown
        again.
      </p>
      {view.secret_problem ? (
        <ErrorNote>{view.secret_problem}</ErrorNote>
      ) : null}

      {/* Item 1: one model at a time; the same provider may be added again. No <form>, so no "save password?". */}
      <div
        className="mb-3 grid grid-cols-1 gap-2 md:grid-cols-[1fr_1fr_1.4fr_auto]"
        role="group"
        aria-label="Add a model"
      >
        <label className="flex flex-col gap-1 text-[13px]">
          Provider
          <select
            data-testid="add-provider"
            className={inputClass}
            value={preset}
            onChange={(e) => {
              setPreset(e.target.value);
              setModel("");
              setFailure(null);
              setSwitched(null);
            }}
          >
            {view.providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[13px]">
          Model
          <input
            data-testid="add-model"
            className={inputClass}
            list="model-options"
            value={model}
            placeholder="Best current model (from the live list)"
            onChange={(e) => setModel(e.target.value)}
          />
          <datalist id="model-options">
            {provider?.models.map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        </label>
        <label className="flex flex-col gap-1 text-[13px]">
          <span className="flex items-center gap-1.5">
            <KeyRound aria-hidden="true" className="h-3.5 w-3.5" /> API key
          </span>
          <input
            data-testid="add-key"
            name="founderos-model-key"
            type={masked ? "text" : "password"}
            className={cn(inputClass, masked && "secret-field")}
            autoComplete="off"
            spellCheck={false}
            data-lpignore="true"
            data-1p-ignore="true"
            data-form-type="other"
            value={apiKey}
            placeholder={
              provider?.key_hint
                ? `From ${provider.key_hint}`
                : "Paste your API key"
            }
            onChange={(e) => pasted(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void add();
            }}
          />
        </label>
        <div className="flex items-end">
          <Button
            data-testid="add-model-button"
            onClick={() => void add()}
            disabled={busy || !apiKey.trim()}
          >
            {busy ? "Testing…" : "Add"}
          </Button>
        </div>
        {provider?.custom_base_url ? (
          <label className="flex flex-col gap-1 text-[13px] md:col-span-4">
            Base URL
            <input
              data-testid="add-base-url"
              className={inputClass}
              value={baseUrl}
              placeholder="https://api.example.com/v1"
              onChange={(e) => setBaseUrl(e.target.value)}
            />
          </label>
        ) : null}
      </div>
      {switched ? (
        <p
          className="mb-2 text-xs text-foreground"
          role="status"
          data-testid="key-switched"
        >
          {switched}
        </p>
      ) : null}
      {failure ? <ErrorNote>{failure}</ErrorNote> : null}
      {added ? (
        <p
          className="mb-2 text-xs text-ok"
          role="status"
          data-testid="model-added"
        >
          {added}
        </p>
      ) : null}
      {hint ? (
        <p
          className="mb-2 text-xs text-muted-foreground"
          data-testid="model-hint"
        >
          {hint}
        </p>
      ) : null}

      {/* Item 2: top = tried first. Drag the handle, or use the arrows. */}
      <table
        className="mt-2 w-full text-left text-[13px]"
        data-testid="model-table"
      >
        <thead className="text-xs text-muted-foreground">
          <tr>
            <th className="w-16 py-1" aria-label="Order" />
            <th className="py-1">Provider</th>
            <th className="py-1">Model</th>
            <th className="py-1">Key</th>
            <th className="py-1">Status</th>
            <th className="py-1">On</th>
            <th className="py-1" aria-label="Delete" />
          </tr>
        </thead>
        <tbody>
          {view.rows.map((row, i) => (
            <tr
              key={row.id}
              data-testid="model-row"
              draggable
              onDragStart={() => setDragging(row.id)}
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => {
                if (dragging) move(dragging, i);
                setDragging(null);
              }}
              className={cn(
                "border-t border-border",
                dragging === row.id && "opacity-50",
              )}
            >
              <td className="py-1.5">
                <span className="flex items-center gap-0.5">
                  <GripVertical
                    aria-hidden="true"
                    className="h-4 w-4 cursor-grab text-muted-foreground"
                  />
                  <button
                    type="button"
                    aria-label={`Move ${row.provider} ${row.model} up`}
                    disabled={i === 0}
                    onClick={() => move(row.id, i - 1)}
                    className="rounded p-0.5 disabled:opacity-30"
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Move ${row.provider} ${row.model} down`}
                    disabled={i === view.rows.length - 1}
                    onClick={() => move(row.id, i + 1)}
                    className="rounded p-0.5 disabled:opacity-30"
                  >
                    <ArrowDown className="h-3.5 w-3.5" />
                  </button>
                </span>
              </td>
              <td className="py-1.5">{row.provider}</td>
              <td className="py-1.5 font-mono text-xs">
                {(row.models?.length ?? 0) > 1 ? (
                  <select
                    data-testid="row-model"
                    aria-label={`${row.provider} model`}
                    className="h-8 max-w-[16rem] rounded-md border border-border-strong bg-background px-1 font-mono text-xs"
                    value={row.model}
                    onChange={(e) =>
                      void act(() => setRowModel(row.id, e.target.value))
                    }
                  >
                    {row.models?.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </select>
                ) : (
                  row.model || (
                    <span className="font-sans text-muted-foreground">
                      picked when it answers
                    </span>
                  )
                )}
                {row.note ? (
                  <p
                    data-testid="row-note"
                    className="mt-0.5 font-sans text-[11px] text-muted-foreground"
                  >
                    {row.note}
                  </p>
                ) : null}
              </td>
              <td className="py-1.5 font-mono text-xs">{row.key}</td>
              <td className="py-1.5">
                <span
                  data-testid="model-status"
                  title={row.status_tip || undefined}
                  className={cn(
                    "rounded-full border px-2 py-0.5 text-xs",
                    STATUS_CLASS[row.status],
                  )}
                >
                  {statusText(row)}
                </span>
                {/* F154: check the key now; the result shows here, in the row */}
                <button
                  type="button"
                  data-testid="row-test"
                  aria-label={`Test ${row.provider} ${row.model}`}
                  disabled={testing === row.id}
                  onClick={() => void runTest(row.id)}
                  className="ml-2 rounded-md border border-border-strong px-2 py-0.5 text-xs disabled:opacity-50"
                >
                  {testing === row.id ? "Testing…" : "Test"}
                </button>
                {row.test ? (
                  <p
                    data-testid="row-test-result"
                    className={cn(
                      "mt-0.5 text-[11px]",
                      row.test.ok ? "text-ok" : "text-muted-foreground",
                    )}
                  >
                    {row.test.text}
                  </p>
                ) : null}
              </td>
              <td className="py-1.5">
                <input
                  type="checkbox"
                  aria-label={`${row.provider} ${row.model} on`}
                  checked={row.enabled}
                  disabled={view.local_only}
                  onChange={(e) =>
                    void act(() => setModelEnabled(row.id, e.target.checked))
                  }
                />
              </td>
              <td className="py-1.5">
                <button
                  type="button"
                  aria-label={`Delete ${row.provider} ${row.model}`}
                  onClick={() => void act(() => deleteModel(row.id))}
                  className="rounded p-1 text-muted-foreground hover:text-danger"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </td>
            </tr>
          ))}
          {/* Item 3: Local is always the last row: no key, never moved or deleted. */}
          <tr
            data-testid="model-row-local"
            className="border-t border-border text-muted-foreground"
          >
            <td className="py-1.5" />
            <td className="py-1.5 text-foreground">
              {view.local.provider} ({view.local.title})
            </td>
            <td className="py-1.5 font-mono text-xs">{view.local.model}</td>
            <td className="py-1.5 text-xs">no key</td>
            <td className="py-1.5">
              <span
                className={cn(
                  "rounded-full border px-2 py-0.5 text-xs",
                  STATUS_CLASS.ready,
                )}
              >
                {view.local.status_text}
              </span>
            </td>
            <td className="py-1.5 text-xs">always</td>
            <td className="py-1.5" />
          </tr>
        </tbody>
      </table>

      <fieldset
        className="mt-3 flex flex-wrap items-center gap-4 text-[13px]"
        disabled={view.rows.length < 2}
      >
        <legend className="sr-only">Mode</legend>
        <label className="flex items-center gap-1.5">
          <input
            type="radio"
            name="model-mode"
            data-testid="mode-fallback"
            checked={view.mode === "fallback"}
            onChange={() =>
              void act(() => setModelOptions({ mode: "fallback" }))
            }
          />
          In order (fallback)
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="radio"
            name="model-mode"
            data-testid="mode-share"
            checked={view.mode === "share"}
            onChange={() => void act(() => setModelOptions({ mode: "share" }))}
          />
          Share the load
        </label>
      </fieldset>
    </section>
  );
}
