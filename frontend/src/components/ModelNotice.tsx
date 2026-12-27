import { Info, X } from "lucide-react";
import { useState } from "react";

import type { HealthState } from "@/hooks/useHealth";

/**
 * B4-fix1 F2, F3: what to do about Strata, on every page and at the moment it matters ("The voice models are ready. Now
 * start Strata …"). It goes away by itself once it is done; the owner can close it too.
 */
export function ModelNotice({ health }: { health: HealthState }) {
  const [closed, setClosed] = useState("");
  const notice = health.kind === "ready" ? health.data.notice : null;
  if (!notice || closed === notice.kind) return null;
  return (
    <div
      role="status"
      className="print-hide flex items-center gap-2.5 border-b border-attention-border bg-attention px-4 py-1.5 text-[13px] text-foreground md:px-6"
      data-testid="model-notice"
      data-kind={notice.kind}
    >
      <Info aria-hidden="true" className="h-4 w-4 shrink-0" />
      <p className="flex-1">{notice.text}</p>
      <button
        type="button"
        onClick={() => setClosed(notice.kind)}
        aria-label="Close this notice"
        className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md hover:bg-accent md:h-9 md:w-9"
      >
        <X aria-hidden="true" className="h-4 w-4" />
      </button>
    </div>
  );
}
