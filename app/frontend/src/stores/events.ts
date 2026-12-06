// stores/events.ts: 運用イベント一覧のポーリング取得
// 対応要件: OPB-REQ-F0512, F0513, F0521
//
// targets.ts と同じ fetchX/startPolling/stopPolling のパターンを踏襲しつつ、
// フィルタ・ソート・ホスト絞り込み用のクエリパラメータ組み立てを追加する。
// フィルタ・ソート・ホストいずれかが変わった場合は fetchEvents 呼び出しにより即時再取得され、
// 以後はその条件（内部に記憶した最新の params）のままポーリングを継続する
// （14-DESIGN-event-monitoring.md「イベント監視パネルの表示・ソート・フィルタ・自動更新」）。

import { writable } from "svelte/store";
import { basePath, notifySessionExpired } from "./session";

export type EventType =
  | "system_log"
  | "redmine_log"
  | "auth"
  | "resource_threshold"
  | "container"
  | "process"
  | "job"
  | "monitoring_error";

export type EventSeverity = "info" | "warning" | "critical";

export interface OpEvent {
  id: number;
  occurred_at: string;
  host_id: string | null;
  instance_key: string | null;
  instance_display_name: string | null;
  event_type: EventType;
  severity: EventSeverity;
  message: string;
  detail: string | null;
}

export interface EventQueryParams {
  host?: string | null;
  instance?: string | null;
  type?: string | null;
  severity?: string | null;
  order?: "asc" | "desc";
  limit?: number;
}

export const events = writable<OpEvent[]>([]);

let intervalId: ReturnType<typeof setInterval> | undefined;
let lastParams: EventQueryParams = {};

function buildQueryString(params: EventQueryParams): string {
  const search = new URLSearchParams();
  // 14-DESIGNのAPI表の列順（host, instance, type, severity, order, limit）で積む
  if (params.host !== undefined && params.host !== null) {
    search.set("host", params.host);
  }
  if (params.instance !== undefined && params.instance !== null) {
    search.set("instance", params.instance);
  }
  if (params.type !== undefined && params.type !== null) {
    search.set("type", params.type);
  }
  if (params.severity !== undefined && params.severity !== null) {
    search.set("severity", params.severity);
  }
  if (params.order !== undefined && params.order !== null) {
    search.set("order", params.order);
  }
  if (params.limit !== undefined && params.limit !== null) {
    search.set("limit", String(params.limit));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

export async function fetchEvents(params: EventQueryParams = {}): Promise<void> {
  lastParams = params;

  const response = await fetch(`${basePath()}/api/events${buildQueryString(params)}`, {
    credentials: "include",
  });

  if (!response.ok) {
    if (response.status === 401) {
      notifySessionExpired(); // OPB-REQ-F0409
    }
    events.set([]);
    return;
  }

  const body = (await response.json()) as OpEvent[];
  events.set(body);
}

/** 呼び出し直後に直近のparamsで1回取得し、以後intervalMs間隔でポーリングする */
export function startPolling(intervalMs: number = 20000): void {
  stopPolling();
  void fetchEvents(lastParams);
  intervalId = setInterval(() => {
    void fetchEvents(lastParams);
  }, intervalMs);
}

export function stopPolling(): void {
  if (intervalId !== undefined) {
    clearInterval(intervalId);
    intervalId = undefined;
  }
}
