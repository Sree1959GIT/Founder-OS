// Typed client for the FounderOS backend. All calls go through the Vite proxy (/api -> :8000).

import { playClip } from "@/lib/player";

export type DependencyState =
  | "ok"
  | "degraded"
  | "unavailable"
  | "not_configured"
  | "checking";

export interface DependencyStatus {
  name: string;
  state: DependencyState;
  detail: string;
  required: boolean;
  info: Record<string, unknown>;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  workspace_id: string;
  currency: string;
  checked_at: string;
  dependencies: DependencyStatus[];
  /** M7g-2b (F43): new each time the backend starts. */
  boot?: string;
  /** B4b: "Basic mode · no chat model" while no chat model answers; "" otherwise. */
  mode?: string;
  /** B4-fix2 F17: the chat model runs on this PC's graphics card (Strata or Ollama): Lite mode by itself. */
  chat_on_this_pc?: boolean;
  /** B4-fix3 F29, B4-fix6 F49: the card is nearly full, whose memory grew and what to do, or "". */
  gpu_warning?: string;
  /** B4-fix1 F2, F3: what to do about Strata now ("Now start Strata"), or null. */
  notice?: { kind: "wait_for_voice" | "start_strata" | "restart_strata"; text: string } | null;
  /** B4a: Strata as the chat model, with its state from the probes ("Local · Qwen4", "Local · warming up"). */
  local_model?: {
    provider: string;
    model: string;
    label: string;
    state: "off" | "loading" | "warming_up" | "ready" | "slow";
    text: string;
    detail: string;
  } | null;
}

export interface SourceRef {
  table: string;
  file: string;
  sheet: string | null;
  rows: string;
  row_count: number;
}

export interface Lineage {
  metric: string;
  sql: string[];
  source_files: string[];
  source_rows: SourceRef[];
  formula: string;
  inputs: Record<string, number | null>;
  period: string | null;
  computed_at: string;
}

export interface MetricResult {
  metric: string;
  label: string;
  value: number | null;
  unit: string;
  as_of: string;
  note: string | null;
  detail: Record<string, unknown> | null;
  lineage: Lineage;
}

export interface Citation {
  path: string;
  heading: string;
  chunk_id: string;
}

export interface AgentInstance {
  id: string;
  type: string;
  name: string;
  brief: string;
  provider: string;
  model: string;
  is_cloud: boolean;
}

export interface Artifact {
  id: string;
  kind: string;
  title: string;
  agent_id: string;
  data: Record<string, unknown>;
  lineage: Lineage[];
  citations: Citation[];
}

export interface CostItem {
  key: string;
  name: string;
  cadence: "one_off" | "monthly" | "count" | "percent" | "points";
  low: number;
  base: number;
  high: number;
  basis: "assumption" | "founder" | "data";
  /** A currency code, "%", "pts", "people" or "months": what low, base and high are in. */
  unit?: string;
}

export interface CostCase {
  name: "low" | "base" | "high";
  one_off: number;
  monthly: number;
  base_runway_months: number | null;
  scenario_runway_months: number | null;
  runway_change_months: number | null;
}

export interface CostModel {
  subject: string;
  items: CostItem[];
  cases: CostCase[];
  cost_per_person_monthly: number | null;
  currency: string;
  as_of: string;
  formula: string;
  sources: string[];
  scope_note: string;
}

export interface OptionCost {
  name: string;
  note: string;
  one_off: number;
  monthly: number;
  runway_change_months: number | null;
  modelled: boolean;
  is_full: boolean;
  trade_off: string;
  basis: string;
}

export interface GoalCheck {
  goal: string;
  status: string;
  sentence: string;
}

export interface DecisionFrame {
  type: string;
  subject: string;
  message: string;
  cost_model: CostModel | null;
  options: OptionCost[];
  default_option: string;
  /** F133: the meeting settled the leading option; no later memo moves it. */
  settled?: boolean;
  goals: GoalCheck[];
  questions: string[];
  currency: string;
  as_of: string;
}

export interface VerificationView {
  state: "verified" | "assumptions" | "not_verified" | "not_run";
  reasons: string[];
  assumptions: string[];
  removed_claims: number;
  sources: string[];
}

export interface MemoRef {
  path: string;
  title: string;
  status: string;
  review_date: string;
  chosen: string;
  decision_type: string;
  predictions: string[];
  kill_criteria: string[];
  open_numbers: string[];
  assumptions_to_confirm: number;
  verified: boolean;
}

export interface AgentResult {
  agent_id: string;
  type: string;
  name: string;
  brief: string;
  text: string;
  status: "done" | "failed" | "cancelled";
  error: string | null;
  verified: boolean | null;
  removed: string[];
  citations: Citation[];
  artifacts: Artifact[];
  provider: string;
  model: string;
  elapsed_ms: number;
  est_cost_usd: number | null;
}

export interface MetricOut {
  metric: string;
  label: string;
  value: number | null;
  unit: string;
  as_of: string;
  agent_id: string;
  lineage: Lineage;
}

export interface ChatResult {
  run_id: string;
  message: string;
  answer: string;
  intent: string;
  decision_type: string | null;
  reversibility: "one_way" | "two_way" | null;
  planner: string;
  team: AgentInstance[];
  approved: boolean;
  agents: AgentResult[];
  metrics: MetricOut[];
  artifacts: Artifact[];
  citations: Citation[];
  decision_frame: DecisionFrame | null;
  assumptions_to_confirm: number;
  memo: MemoRef | null;
  est_cost_usd: number | null;
  /** F12b: the cost in the member's currency ("about ₹26"; "free" on Qwen). Absent from older runs. */
  cost_shown?: string;
  /** F13: the option proposed before this answer, when the proposal changed. */
  proposal_changed_from?: string;
  verified: boolean;
  /** The badge's state, with reasons that never name a removed figure. Absent from older runs. */
  verification?: VerificationView;
  /** Audit trail only: may name a removed figure, so the UI shows how many, never the text. */
  issues: string[];
  advisor_provider: string;
  advisor_model: string;
  timings_ms: Record<string, number>;
  elapsed_ms: number;
  status: string;
}

export interface AgentEvent {
  seq: number;
  type: string;
  run_id: string;
  agent_id: string | null;
  at: string;
  data: Record<string, unknown>;
}

export interface OpenMeeting {
  run_id: string;
  topic: string;
  question: string;
}

export interface TurnOutcome {
  session_id: string;
  kind: string | null;
  classified_by: string | null;
  reply: string;
  run_id: string | null;
  amendment_id: string | null;
  queue_id: string | null;
  started_run?: boolean;
  /** This turn answered an offer on screen in words ("yes", "restart", "ask it"): its card and the canvas follow. */
  answered?: {
    what: "amendment" | "queue";
    id: string;
    accept: boolean;
  } | null;
  /** M7g-2a: "boardroom" once a discussion is agreed: the app moves to Workspace with the Advisor seated. */
  go_to?: string | null;
  /** M7g-2a: the one agent the founder asked for ("advisor": back to the Advisor and the whole team). */
  talking_to?: string | null;
  /** B4-fix4 F36: who the owner's next words go to: a seat he selected, or "advisor" (no seat selected). */
  selected?: string | null;
  /** M7g-2b (F50): the closing summary, as it is said aloud (its figures are code's). */
  spoken?: string;
  /** M7g-2b (F50): "closed" once the meeting ends: the team leaves the table; the decision stays open. */
  meeting?: string | null;
  /** MEETING_SPEC §11.15: the meeting's roster seated at the table (from the floor); null outside a meeting. */
  seats?: string[] | null;
  /** F179 (fix round 11): the decision a one-to-one carries (the table's topic). */
  topic?: string | null;
  /** B4-fix3 F32: the meeting at the table; null when none is open (absent: an older server, or not said). */
  open_meeting?: OpenMeeting | null;
  /** §11.46: the run of a decision the owner just dropped. */
  dropped?: string | null;
}

export interface TeamEdit {
  briefs?: Record<string, string>;
  remove?: string[];
  add?: { type: string; brief: string }[];
  local_only?: boolean;
}

export interface ScenarioAdjustments {
  price_change_pct: number;
  churn_change_pts: number;
  cac_change_pct: number;
  new_hires: number;
  spend_change_monthly: number;
  one_off_cost: number;
}

export interface Assumption {
  name: string;
  value: number;
  unit: string;
  basis?: string;
  label?: string;
}

export interface ScenarioResult {
  as_of: string;
  currency: string;
  points: { month: string; base_cash: number; scenario_cash: number }[];
  growth_assumption: string;
  base_zero_cash_month: string | null;
  scenario_zero_cash_month: string | null;
  base_runway_months: number | null;
  scenario_runway_months: number | null;
  labels: Record<string, string>;
  drivers: Record<string, number>;
  elapsed_ms: number;
  lineage: Lineage;
}

export interface MonteCarloResult {
  runs: number;
  points: { month: string; p10: number; p50: number; p90: number }[];
  runway_label: string;
  runway_p10: number | null;
  runway_p50: number | null;
  runway_p90: number | null;
  probability_cash_out_within_12_months: number;
  growth_assumption: string;
  elapsed_ms: number;
  lineage: Lineage;
}

export interface VaultNoteInfo {
  path: string;
  title: string;
  folder: string;
  kind: string;
  tags: string[];
  size: number;
  modified: string;
  backlinks: number;
}

export interface VaultNote {
  path: string;
  kind: string;
  title?: string;
  content?: string;
  body?: string;
  frontmatter?: Record<string, unknown>;
  /** When the file last changed (ISO). */
  modified?: string;
  backlinks: string[];
  links?: unknown[];
}

export interface SearchHit {
  citation?: Citation;
  path?: string;
  heading?: string;
  text?: string;
  snippet?: string;
  score?: number;
}

export interface LoadedTable {
  table: string;
  source_file: string;
  sheet: string | null;
  rows: number;
  columns: Record<string, string>;
  ingested_at: string;
}

export interface SettingsView {
  cloud_allowed: boolean;
  deep_provider: string;
  agent_models: Record<string, string>;
  cloud_monthly_cap_usd: number;
  team_approval: "always" | "cloud_only" | "never";
  max_local_agents: number;
  max_cloud_agents: number;
  providers: { name: string; configured: boolean }[];
  agents: {
    type: string;
    title: string;
    privacy: "local" | "cloud_allowed" | "cloud";
    job: string;
  }[];
  spend: {
    month?: string;
    spent_usd?: number;
    cap_usd?: number;
    remaining_usd?: number;
    over_cap?: boolean;
  };
  privacy_note: string;
  /** B3-fix2 item 23: settings saved here that differ from .env, with the .env value each overrides. */
  overrides?: Record<string, unknown>;
  /** F6: the verified AI model card choice in use for the deep-work agents, or null (Qwen / .env). */
  ai_model?: AIModelInUse | null;
  /** F4: a key that can be used exists (a verified AI model key, or a .env key). Cloud can only be ticked on then. */
  cloud_usable?: boolean;
  /** F12: the member's currency ("" until chosen: the browser's region is used) and today's rate. */
  member_currency?: string;
  fx?: FxInfo;
  /** B1e item 5: the owner's model choice as it is now (Local only / Cloud only), and whether Cloud can be chosen. */
  model_mode?: "local" | "cloud";
  cloud_possible?: boolean;
}
export interface AIModelInUse {
  preset: string;
  label: string;
  model: string;
  /** "Gemini · gemini-3.8-flash (from AI model)" */
  text: string;
}
export interface FxInfo {
  asked: string;
  /** The currency shown: the member's, or USD when there is no rate for it. */
  currency: string;
  symbol: string;
  /** USD → currency */
  rate: number;
  as_of: string | null;
  source: string;
}

export interface Criterion {
  name: string;
  weight: number;
  direction: "benefit" | "cost";
  axis: "value" | "feasibility" | null;
}

export interface ScoredOption {
  name: string;
  scores: Record<string, number>;
  cost: number | null;
  /** Founder F14: the open decision this entry is for (one entry per decision), and its latest memo. */
  decision?: string | null;
  memo?: string | null;
}

export interface OptionScore {
  name: string;
  total: number;
  rank: number;
  value: number | null;
  feasibility: number | null;
  quadrant: string | null;
  cost: number | null;
}

export interface PrioritiesView {
  criteria: Criterion[];
  options: ScoredOption[];
  scoring: {
    weights: Record<string, number>;
    options: OptionScore[];
    formula: string;
  } | null;
  path: string;
  warning?: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { Accept: "application/json", ...init?.headers },
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError("Backend not reachable");
  }
  if (!response.ok) {
    let detail = `Backend answered ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // keep the status line
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const fetchHealth = (signal?: AbortSignal) =>
  request<HealthResponse>("/api/health", { signal });

export const fetchSummary = (signal?: AbortSignal) =>
  request<{ metrics: MetricResult[]; unavailable: Record<string, string> }>(
    "/api/metrics/summary",
    { signal },
  );
export const fetchMetric = (name: string, signal?: AbortSignal) =>
  request<MetricResult>(`/api/metrics/${name}`, { signal });

export const postTurn = (text: string, sessionId: string | null) =>
  send<TurnOutcome>("/api/conversation/turn", "POST", {
    text,
    session_id: sessionId,
  });
/** B3-fix5 C2: Home's thread card opens the thread by its id (voice off; with voice on, `open_thread` on the socket). */
export const postOpenThread = (threadId: string, sessionId: string | null) =>
  send<TurnOutcome>(`/api/threads/${encodeURIComponent(threadId)}/open`, "POST", {
    session_id: sessionId,
  });
/** MEETING_SPEC §11.19: the owner left the boardroom; during "memo or keep open?" the meeting is kept open quietly. */
export const leftBoardroom = (sessionId: string) =>
  send<TurnOutcome | null>(`/api/conversation/${sessionId}/left`, "POST", {});

/** MEETING_SPEC §11.46: the open decision is dropped (kept in its record, no longer offered). */
export const dropDecision = (sessionId: string, runId: string) =>
  send<{ dropped: boolean }>(
    `/api/conversation/${sessionId}/drop/${runId}`,
    "POST",
    {},
  );
export const setQuiet = (sessionId: string, quiet: boolean) =>
  send<{ quiet: boolean }>(`/api/conversation/${sessionId}/quiet`, "POST", {
    quiet,
  });
export const answerAmendment = (
  sessionId: string,
  id: string,
  accept: boolean,
) =>
  send<{ accepted: boolean; run_id: string | null; replaces?: string }>(
    `/api/conversation/${sessionId}/amendments/${id}`,
    "POST",
    {
      accept,
    },
  );
export const answerQueue = (sessionId: string, id: string, accept: boolean) =>
  send<{ accepted: boolean; run_id: string | null }>(
    `/api/conversation/${sessionId}/queue/${id}`,
    "POST",
    { accept },
  );

export const fetchRun = (runId: string) =>
  request<{
    run_id: string;
    status: string;
    result: ChatResult | null;
    message: string;
  }>(`/api/runs/${runId}`);
export const approveRun = (runId: string, approved: boolean, edit?: TeamEdit) =>
  send<unknown>(`/api/runs/${runId}/approve`, "POST", {
    approved,
    edit: edit ?? null,
  });
export const cancelRun = (runId: string) =>
  send<unknown>(`/api/runs/${runId}/cancel`, "POST");
/** Founder F8: "Continue on Qwen on our server" / "Keep waiting" for a slow cloud agent. */
export const continueOnLocal = (runId: string, agentId: string) =>
  send<unknown>(`/api/runs/${runId}/agents/${agentId}/continue-local`, "POST");
export const keepWaiting = (runId: string, agentId: string) =>
  send<unknown>(`/api/runs/${runId}/agents/${agentId}/keep-waiting`, "POST");
export const cancelAgent = (runId: string, agentId: string) =>
  send<unknown>(`/api/runs/${runId}/agents/${agentId}/cancel`, "POST");
export const rerunAgent = (runId: string, agentId: string, brief?: string) =>
  send<{ restarted: boolean; run_id: string }>(
    `/api/runs/${runId}/agents/${agentId}/rerun`,
    "POST",
    {
      brief: brief ?? null,
    },
  );

export const postScenario = (
  adjustments: Partial<ScenarioAdjustments>,
  signal?: AbortSignal,
) =>
  request<ScenarioResult>("/api/scenario", {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(adjustments),
  });
export const postMonteCarlo = (
  adjustments: Partial<ScenarioAdjustments>,
  signal?: AbortSignal,
) =>
  request<MonteCarloResult>("/api/scenario/montecarlo", {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ adjustments, runs: 1000 }),
  });

export const fetchNotes = (folder?: string) =>
  request<{ notes: VaultNoteInfo[]; count: number }>(
    `/api/vault/notes${folder ? `?folder=${encodeURIComponent(folder)}` : ""}`,
  );
const notePath = (path: string) =>
  path.split("/").map(encodeURIComponent).join("/");
export const fetchNote = (path: string) =>
  request<VaultNote>(`/api/vault/notes/${notePath(path)}`);
export const saveNote = (path: string, content: string) =>
  send<VaultNote>(`/api/vault/notes/${notePath(path)}`, "PUT", { content });
export const searchVault = (q: string) =>
  request<{ results?: SearchHit[]; note?: string }>(
    `/api/search?q=${encodeURIComponent(q)}&k=8`,
  );
export const fetchVaultStatus = () =>
  request<Record<string, unknown>>("/api/vault/status");

async function upload<T>(
  path: string,
  file: File,
  extra?: Record<string, string>,
): Promise<T> {
  const form = new FormData();
  form.append("file", file);
  Object.entries(extra ?? {}).forEach(([k, v]) => form.append(k, v));
  return request<T>(path, { method: "POST", body: form });
}
export const uploadVaultFile = (file: File) =>
  upload<{ path: string; error?: string | null }>("/api/vault/upload", file);
export interface UploadConflict {
  table: string;
  existing_rows: number;
  existing_source: string | null;
  incoming_rows: number;
  incoming_source: string;
}
export interface BackupInfo {
  id: string;
  table: string;
  rows: number;
  source_file: string | null;
  saved_at: string;
  made_by: "upload" | "append" | "mapping" | "sample" | "restore";
  /** What replaced this version, e.g. "before uploading one_row.csv". */
  label: string;
  clean_sample: boolean;
}
export type UploadMode = "check" | "replace" | "append";
export interface UploadOutcome {
  tables: { table: string; rows: number; source_file: string }[];
  conflicts: UploadConflict[];
  backups: BackupInfo[];
}
/** "check" writes nothing when a table already holds rows: it returns the conflicts for the founder to choose. */
export const uploadDataFile = (
  file: File,
  table?: string,
  mode: UploadMode = "check",
  via: "upload" | "mapping" = "upload",
) =>
  upload<UploadOutcome>("/api/data/upload", file, {
    ...(table ? { table } : {}),
    mode,
    via,
  });
export const fetchBackups = () => request<BackupInfo[]>("/api/data/backups");
export const undoUpload = (table: string, versionId?: string) =>
  send<{ restored: BackupInfo }>("/api/data/undo", "POST", {
    table,
    ...(versionId ? { version_id: versionId } : {}),
  });

export interface CanonicalTable {
  table: string;
  description: string;
  columns: { name: string; type: string; required: boolean }[];
}
export interface SheetMapping {
  table: string;
  columns: Record<string, string>;
}
export const fetchTables = () =>
  request<{ loaded: LoadedTable[]; canonical: CanonicalTable[] }>(
    "/api/data/tables",
  );
export const fetchMappings = () =>
  request<Record<string, SheetMapping>>("/api/data/mappings");
export const putMapping = (key: string, mapping: SheetMapping) =>
  send<Record<string, SheetMapping>>("/api/data/mappings", "PUT", {
    key,
    ...mapping,
  });
export const loadSample = () =>
  send<{ tables: unknown[] }>("/api/data/load-sample", "POST");

export const fetchSettings = () => request<SettingsView>("/api/settings");

/** M7a: the AI model card. The API never returns a key: only `key_masked` ("••••abcd"). */
export interface AIModelPreset {
  id: string;
  label: string;
  title: string;
  needs_key: boolean;
  custom_base_url: boolean;
  base_url: string;
  default_model: string;
  key_hint: string;
}
export interface AIModelView {
  in_use: {
    preset: string;
    label: string;
    model: string;
    verified: boolean;
    local: boolean;
  };
  saved: {
    preset: string;
    label: string;
    model: string;
    base_url: string;
    key_masked: string;
    verified_at: string | null;
    unreadable: boolean;
    /** F3: the text/chat models this key could use at its test, best first (fills "Change model"). */
    models: AIModelOption[];
  } | null;
  cloud_paused: boolean;
  secret_ready: boolean;
  secret_problem: string | null;
  test_timeout_s: number;
  /** F3: key prefixes → preset id, most specific first ("sk-ant-" before "sk-"). */
  key_shapes: { prefix: string; preset: string }[];
  presets: AIModelPreset[];
}
export interface AIModelOption {
  id: string;
  label: string;
}
export type AIModelCode =
  | "ok"
  | "wrong_key"
  | "no_credit"
  | "busy"
  | "free_limit"
  | "slow"
  | "server_error"
  | "unreachable"
  | "model_not_found"
  | "bad_url"
  | "missing"
  | "no_secret"
  | "unknown_provider"
  | "other";
export interface AIModelTestResult {
  ok: boolean;
  code: AIModelCode;
  message: string;
  /** The preset the key was tested with (found from the key's shape when none was picked). */
  preset?: string;
  view: AIModelView;
}
export const fetchAIModel = () =>
  request<AIModelView>("/api/settings/ai-model");
export const testAIModel = (body: {
  preset: string;
  model: string;
  base_url: string;
  api_key: string;
}) => send<AIModelTestResult>("/api/settings/ai-model/test", "POST", body);
export const switchToLocalAIModel = () =>
  send<AIModelView>("/api/settings/ai-model/use-local", "POST");
export const removeAIModelKey = () =>
  send<AIModelView>("/api/settings/ai-model/key", "DELETE");
/** M7h-lite (founder, 8 Dec): the member's list of AI models, tried top first; Local (Qwen) always last. */
export type ModelRowStatus = "ready" | "cooling" | "failed" | "off" | "pending";
export interface ModelRowView {
  id: string;
  preset: string;
  provider: string;
  model: string;
  /** The key's last 3 characters only ("•••abc"). */
  key: string;
  enabled: boolean;
  status: ModelRowStatus;
  /** "Ready", "Cooling until 14:05", "Key failed: the key was refused", "Off". */
  status_text: string;
  cooling_until: number | null;
  price_known: boolean;
  /** F143: the provider's live list of chat models for this key (the row's dropdown). */
  models?: string[];
  /** F143: a quiet note after a retired model was re-picked from the live list. */
  note?: string;
  /** F151: the provider's actual reason (pending or failed), for the status tooltip. */
  status_tip?: string;
  /** F151: when a "not checked yet" row was last tried, hh:mm. */
  last_tried?: string | null;
  /** F154: a 429 (rate limit or quota): the row rests until `back_at` (a timestamp). */
  limited?: boolean;
  back_at?: number | null;
  /** F154: the result of the row's "Test" button ("Works · tested 14:05", "Rate limited · back at 14:06"). */
  test?: { ok: boolean; text: string; at: string } | null;
}
export interface ModelProviderOption {
  id: string;
  label: string;
  custom_base_url: boolean;
  key_hint: string;
  models: string[];
}
export interface ModelListView {
  rows: ModelRowView[];
  local: {
    provider: string;
    model: string;
    title: string;
    status: string;
    status_text: string;
  };
  mode: "fallback" | "share";
  local_only: boolean;
  secret_ready: boolean;
  secret_problem: string | null;
  providers: ModelProviderOption[];
  /** F139: which provider issued a key, from how it starts (most specific prefix first). */
  key_shapes?: { prefix: string; preset: string }[];
}
export interface ModelAddResult {
  ok: boolean;
  /** "ok", "pending" (F140: saved, the provider was busy; checked again in the background) or why it failed. */
  code: string;
  message: string | null;
  /** F139: "This looks like a Gemini key, so I've switched to Gemini" when the key's prefix chose the provider. */
  switched?: string | null;
  /** F151: "Keys from the same account share one rate limit." when the provider is already listed. */
  hint?: string | null;
  view: ModelListView;
}
export const fetchModelList = () =>
  request<ModelListView>("/api/settings/ai-models");
export const addModel = (body: {
  preset: string;
  model: string;
  base_url: string;
  api_key: string;
}) => send<ModelAddResult>("/api/settings/ai-models/add", "POST", body);
export const setModelEnabled = (id: string, enabled: boolean) =>
  send<ModelListView>(
    `/api/settings/ai-models/rows/${encodeURIComponent(id)}`,
    "PATCH",
    { enabled },
  );
/** F143: another model from the row's live list. */
export const setRowModel = (id: string, model: string) =>
  send<ModelListView>(
    `/api/settings/ai-models/rows/${encodeURIComponent(id)}`,
    "PATCH",
    { model },
  );
/** F154: check the row's key now; the result shows in the row. */
export const testModelRow = (id: string) =>
  send<ModelListView>(
    `/api/settings/ai-models/rows/${encodeURIComponent(id)}/test`,
    "POST",
  );
export const deleteModel = (id: string) =>
  send<ModelListView>(
    `/api/settings/ai-models/rows/${encodeURIComponent(id)}`,
    "DELETE",
  );
export const orderModels = (ids: string[]) =>
  send<ModelListView>("/api/settings/ai-models/order", "POST", { ids });
export const setModelOptions = (options: {
  mode?: "fallback" | "share";
  local_only?: boolean;
}) => send<ModelListView>("/api/settings/ai-models/options", "POST", options);
/** B1e item 5: Local only / Cloud only, applied at once (no restart). */
export const setModelMode = (mode: "local" | "cloud") =>
  send<SettingsView>("/api/settings/model-mode", "PUT", { mode });
export const putSettings = (update: Partial<SettingsView>) =>
  send<SettingsView>("/api/settings", "PUT", update);

export const fetchPriorities = () => request<PrioritiesView>("/api/priorities");
export const putPriorities = (criteria: Criterion[], options: ScoredOption[]) =>
  send<PrioritiesView>("/api/priorities", "PUT", { criteria, options });
/** M7g-2b (F41): take one entry off the Prioritisation Matrix (the last one too). */
export const removePriority = (name: string) =>
  send<PrioritiesView>(
    `/api/priorities/options/${encodeURIComponent(name)}`,
    "DELETE",
  );

/** Reads a run's Advisor text as it is written. Resolves with the final result (or null if the run ended without one). */
export async function streamRun(
  runId: string,
  onDelta: (text: string) => void,
  signal?: AbortSignal,
): Promise<ChatResult | null> {
  const response = await fetch(`/api/runs/${runId}/stream`, {
    signal,
    headers: { Accept: "text/event-stream" },
  });
  if (!response.ok || !response.body)
    throw new ApiError(`Backend answered ${response.status}`, response.status);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result: ChatResult | null = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let end = buffer.indexOf("\n\n");
    while (end >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const frame = parseFrame(block);
      if (frame?.event === "delta")
        onDelta((frame.data as { text: string }).text);
      if (frame?.event === "done") result = frame.data as ChatResult;
      end = buffer.indexOf("\n\n");
    }
  }
  return result;
}

export function parseFrame(
  block: string,
): { event: string; data: unknown } | null {
  let event = "";
  let data = "";
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7);
    if (line.startsWith("data: ")) data += line.slice(6);
  }
  if (!event || !data) return null;
  try {
    return { event, data: JSON.parse(data) as unknown };
  } catch {
    return null;
  }
}

/** Founder F18: earlier versions of one decision's memo, newest first (the memo itself is the latest). */
export interface MemoVersion {
  id: string;
  written_at: string;
  title: string;
  proposed_option: string;
}

export const fetchMemoVersions = (path: string) =>
  request<{ path: string; versions: MemoVersion[] }>(
    `/api/memos/versions?path=${encodeURIComponent(path)}`,
  );

export const fetchMemoVersion = (path: string, id: string) =>
  request<{ id: string; frontmatter: Record<string, unknown>; body: string }>(
    `/api/memos/versions/${encodeURIComponent(id)}?path=${encodeURIComponent(path)}`,
  );

// --- M7g-1: the member's name, the Advisor's opening and the agents' voices -----------------------------------------
export interface ProfileView {
  first_name: string;
  say_as: string;
  /** The name as the voice says it ("say it as", else the spelling). */
  spoken: string;
  asked: boolean;
  introduced: string[];
  /** B4-fix1 F16: quiet piano while the team works. */
  music?: boolean;
}

export interface AgentVoice {
  speaker: string;
  name: string;
  voice: string;
  accent: string;
  sample: string;
}

export const fetchProfile = () => request<ProfileView>("/api/profile");
export const putProfile = (update: { first_name?: string; say_as?: string; music?: boolean }) =>
  send<ProfileView>("/api/profile", "PUT", update);
/** B3 (MEETING_SPEC §11.47): a discussion thread, one topic over days (data/<ws>/threads/<id>.json). */
export interface ThreadView {
  id: string;
  title: string;
  question: string;
  status: "open" | "kept" | "proposed" | "decided" | "dropped"; // B3-fix2 item 6: a memo proposes, he decides
  line: string; // "Kept open on 14 Dec: the team leaned towards Travel-led pilot."
  decision: string;
  memos: string[];
  team: string[];
  open_items: string[];
  context?: string[]; // B4b (6.4): his own words about it, shown as his words, never as the decision
  updated: string;
  meetings: number;
}
export const fetchThreads = () =>
  request<{ threads: ThreadView[]; offer: string }>("/api/threads");

export const fetchOpening = (
  hour: number,
  place: "home" | "boardroom" = "home",
) =>
  request<{ text: string; ask_name: boolean }>(
    `/api/profile/opening?hour=${hour}&place=${place}`,
  );
export const fetchVoices = () =>
  request<{ voices: AgentVoice[] }>("/api/voices");

/**
 * Plays a line in an agent's voice (Settings → Look & voice, and the "You" card's Play button), through the app's
 * one shared player (F48): a new Play stops whatever plays or loads, and the same Play again stops it.
 */
export async function playSample(speaker: string, text = ""): Promise<void> {
  await playClip(`sample:${speaker}:${text}`, async (signal) => {
    let response: Response;
    try {
      response = await fetch("/api/voice/sample", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ speaker, text }),
        signal,
      });
    } catch (err) {
      if (signal.aborted) throw err;
      throw new ApiError("Backend not reachable");
    }
    if (!response.ok) {
      let detail = `Backend answered ${response.status}`;
      try {
        const body = (await response.json()) as { detail?: unknown };
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        // keep the status line
      }
      throw new ApiError(detail, response.status);
    }
    return response.blob();
  });
}
