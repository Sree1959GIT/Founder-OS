/**
 * M7g-2b (F43): after a backend restart an open tab reloads the meeting instead of showing the old one. The backend's
 * sessions and running work are gone, so the saved conversation is dropped and the page starts again from what the
 * backend has now (the vault, memos and the Matrix are on disk and stay). Driven by the health poll the app already has.
 */
import { useEffect } from "react";

import { backendRestarted, clearSaved, freezeSaves } from "@/lib/persist";

/** One look at the backend's boot id: true when it restarted (the saved meeting is cleared and the page reloads). */
export function onBoot(boot: string | undefined, reload: () => void = () => window.location.reload()): boolean {
  if (!backendRestarted(boot)) return false;
  freezeSaves();
  clearSaved();
  reload();
  return true;
}

export function useRestartReload(boot: string | undefined): void {
  useEffect(() => {
    onBoot(boot);
  }, [boot]);
}
