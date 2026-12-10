import { useEffect, useState } from "react";
import { json } from "../../services/api";

export interface RequestStatusData {
  status: string;
  result: string | null;
  action?: { status: string } | null;
}

export const DEFAULT_ACTION_STATUS_LABELS: Record<string, string> = {
  queued: "等待處理",
  dispatched: "已送出指令",
  accepted: "等待設備確認",
  confirmed: "設備已確認",
  rejected: "設備拒絕",
  unknown: "結果未知",
  superseded: "已被新指令取代",
};

export function useRequestStatus(requestId?: string) {
  const [data, setData] = useState<RequestStatusData | null>(null);
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    if (!requestId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await json<RequestStatusData>(
          `/api/requests/${encodeURIComponent(requestId)}`,
        );
        if (!stopped) {
          setData(result);
          setOffline(false);
        }
        if (result.status !== "pending") return;
      } catch {
        if (!stopped) setOffline(true);
      }
      if (!stopped) timer = setTimeout(poll, 2000);
    };
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [requestId]);

  const actionStatus =
    data?.action?.status ??
    (data?.status === "error"
      ? "rejected"
      : data?.status === "done"
        ? "confirmed"
        : "queued");

  return { data, offline, actionStatus };
}
