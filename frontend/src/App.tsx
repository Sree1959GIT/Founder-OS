import { useCallback, useEffect, useRef, useState } from "react";

import { AgentActivity } from "@/components/activity/AgentActivity";
import { AgentWindow } from "@/components/activity/AgentWindow";
import { BoardroomStage, OptionsPanel, PhoneBar } from "@/components/boardroom/Boardroom";
import { CanvasCards } from "@/components/canvas/Canvas";
import { AdvisorPanel } from "@/components/chat/AdvisorPanel";
import { ResizeHandle } from "@/components/layout/ResizeHandle";
import { TopBar } from "@/components/layout/TopBar";
import { MemoView } from "@/components/memo/MemoView";
import { DataPanel } from "@/components/panels/DataPanel";
import { SettingsPanel } from "@/components/panels/SettingsPanel";
import { VaultPanel } from "@/components/panels/VaultPanel";
import { Welcome } from "@/components/welcome/Welcome";
import { useHealth, type HealthState } from "@/hooks/useHealth";
import { useRoute } from "@/hooks/useRoute";
import { fetchSettings, putSettings } from "@/lib/api";
import { browserCurrency, currencyMissing } from "@/lib/currency";
import { LEFT, maxWidth, railShown, RIGHT, shownWidths, usePanelLayout, useViewportWidth } from "@/lib/layout";
import { isDecisionQuestion } from "@/lib/format";
import { cn } from "@/lib/utils";
import { VoiceProvider } from "@/lib/voiceContext";
import { useWorkspace, WorkspaceProvider } from "@/lib/workspace";

/** The Boardroom (M7b): the Advisor on the left, the table and the decision's cards in the middle, the options on
 * the right. On a phone the table comes first, then the options, then the conversation. */
function Workspace({ agentsOpen, toggleAgents }: { agentsOpen: boolean; toggleAgents: () => void }) {
  const { layout, setWidth, reset, toggleLeft, toggleRight, focused, toggleFocus } = usePanelLayout();
  const vw = useViewportWidth();
  const shown = shownWidths(layout, vw);
  return (
    <>
      <div aria-hidden="true" className="glow glow-tomato -left-24 top-24 h-80 w-80" />
      <div aria-hidden="true" className="glow glow-violet -right-24 top-[45%] h-96 w-96" />
      <div className="order-3 flex w-full md:order-none md:w-auto">
        <AdvisorPanel
          width={shown.left}
          collapsed={layout.leftCollapsed}
          onToggle={toggleLeft}
          onAgents={toggleAgents}
          agentsOpen={agentsOpen}
        />
      </div>
      {layout.leftCollapsed ? null : (
        <ResizeHandle
          side="left"
          label="Advisor panel width"
          width={shown.left}
          min={LEFT.min}
          max={maxWidth("left", layout, vw)}
          onResize={(w) => setWidth("left", w)}
          onReset={() => reset("left")}
        />
      )}
      <BoardroomStage focus={{ on: focused, toggle: toggleFocus }}>
        <CanvasCards />
      </BoardroomStage>
      {layout.rightCollapsed ? null : (
        <ResizeHandle
          side="right"
          label="Options panel width"
          width={shown.right}
          min={RIGHT.min}
          max={maxWidth("right", layout, vw)}
          onResize={(w) => setWidth("right", w)}
          onReset={() => reset("right")}
          className="md:hidden lg:block"
        />
      )}
      <OptionsPanel width={railShown(vw) ? shown.right : undefined} collapsed={layout.rightCollapsed} onToggle={toggleRight} />
      <PhoneBar />
    </>
  );
}

/** Founder F22, F31: Home ("#/") is always Welcome; the Boardroom is "#/boardroom" (Workspace, "Continue it?"). */
function Home({ health, agentsOpen, toggleAgents }: { health: HealthState; agentsOpen: boolean; toggleAgents: () => void }) {
  const { state } = useWorkspace();
  const route = useRoute();
  const boardroom = route.path === "boardroom";
  // A decision question spoken on Welcome opens the Boardroom (typed ones and chips go there themselves); small talk
  // picked up by an open mic does not move the page. Home always shows Welcome (F31).
  const yours = state.turns.filter((t) => t.role === "you");
  const asked = yours.length;
  const last = yours[yours.length - 1];
  const lastText = last && last.role === "you" ? last.text : "";
  const seen = useRef(asked);
  useEffect(() => {
    if (asked > seen.current && !boardroom && isDecisionQuestion(lastText)) window.location.hash = "#/boardroom";
    seen.current = asked;
  }, [asked, boardroom, lastText]);
  if (!boardroom) return <Welcome health={health} />;
  return <Workspace agentsOpen={agentsOpen} toggleAgents={toggleAgents} />;
}

function Body({ health, agentsOpen, toggleAgents }: { health: HealthState; agentsOpen: boolean; toggleAgents: () => void }) {
  const route = useRoute();
  switch (route.view) {
    case "activity":
      return <AgentActivity />;
    case "memo":
      return <MemoView path={route.path} />;
    case "data":
      return <DataPanel />;
    case "vault":
      return <VaultPanel path={route.path} />;
    case "settings":
      return <SettingsPanel />;
    default:
      return <Home health={health} agentsOpen={agentsOpen} toggleAgents={toggleAgents} />;
  }
}

export default function App() {
  const health = useHealth();
  const route = useRoute();
  // The agent window stays open across views, so it can watch a run while the founder reads a memo.
  const [agentsOpen, setAgentsOpen] = useState(false);
  const toggleAgents = useCallback(() => setAgentsOpen((open) => !open), []);
  const closeAgents = useCallback(() => setAgentsOpen(false), []);
  // Founder F12: until the member picks a currency in Settings, the browser's region decides (silently, once).
  // Founder F12b: `member_currency` is null until chosen (the check for "" never matched, so prices stayed in US$).
  const ready = health.kind === "ready";
  useEffect(() => {
    if (!ready) return;
    fetchSettings()
      .then((s) => (currencyMissing(s.member_currency) ? putSettings({ member_currency: browserCurrency() }) : null))
      .catch(() => undefined);
  }, [ready]);
  return (
    <WorkspaceProvider>
      <VoiceProvider>
        <Shell health={health} view={route.view} agentsOpen={agentsOpen} toggleAgents={toggleAgents} />
      </VoiceProvider>
      {agentsOpen ? <AgentWindow onClose={closeAgents} /> : null}
    </WorkspaceProvider>
  );
}

function Shell({
  health,
  view,
  agentsOpen,
  toggleAgents,
}: {
  health: HealthState;
  view: ReturnType<typeof useRoute>["view"];
  agentsOpen: boolean;
  toggleAgents: () => void;
}) {
  const route = useRoute();
  const welcome = view === "workspace" && route.path !== "boardroom";
  return (
    <div className="flex min-h-full flex-col bg-background text-foreground">
      <TopBar health={health} route={route} />
      <div className={cn("relative flex flex-1 flex-wrap items-stretch overflow-x-clip md:flex-nowrap", view === "workspace" && !welcome && "pb-24 md:pb-0")}>
        <Body health={health} agentsOpen={agentsOpen} toggleAgents={toggleAgents} />
      </div>
    </div>
  );
}
