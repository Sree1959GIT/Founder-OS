import { useEffect, useState } from "react";

import { fetchThreads, type ThreadView } from "@/lib/api";

/** B3: the threads, newest first (refetched when `refresh` changes). */
export function useThreads(refresh: unknown = null): ThreadView[] {
  const [threads, setThreads] = useState<ThreadView[]>([]);
  useEffect(() => {
    let live = true;
    Promise.resolve()
      .then(() => fetchThreads()) // a page never breaks on the list (an older server has no /api/threads)
      .then((t) => live && Array.isArray(t.threads) && setThreads(t.threads))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [refresh]);
  return threads;
}
