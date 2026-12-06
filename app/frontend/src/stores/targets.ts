// stores/targets.ts: 登録済みインスタンス一覧のポーリング取得
// 対応要件: OPB-REQ-F0503

import { writable } from "svelte/store";
import { basePath, notifySessionExpired } from "./session";

export interface Target {
  id: string;
  host_id: string;
  display_name: string;
  description: string | null;
  image: string | null;
  target_image_tag: string | null;
  runtime_state: "running" | "stopped" | "unknown";
  // 12-DESIGN-instance-list-display-and-service-state.md / 20-DESIGN-INTERNAL.md
  // 「内部設計（追加2）」で追加されたフィールド。GET /api/targets のレスポンスに含まれる。
  service_state: "normal" | "abnormal" | "unknown";
  started_at: string | null;
  product: "redmine" | "redmica" | null;
  // 20-DESIGN-INTERNAL.md「内部設計（追加3）」で追加。RDCが実イメージから検出した
  // 実バージョン。バージョン列はこの値をそのまま表示する（target_image_tagへの
  // フォールバックはopbase側では行わない、04-REQUIREMENTS-CHANGE参照）。
  redmine_version: string | null;
  // ロゴクリック遷移先（backendのTargetEntry.urlに対応）
  url: string;
}

export const targets = writable<Target[]>([]);

let intervalId: ReturnType<typeof setInterval> | undefined;

async function fetchTargets(): Promise<void> {
  const response = await fetch(`${basePath()}/api/targets`, {
    credentials: "include",
  });

  if (!response.ok) {
    if (response.status === 401) {
      notifySessionExpired(); // OPB-REQ-F0409
    }
    targets.set([]);
    return;
  }

  const body = (await response.json()) as Target[];
  targets.set(body);
}

/** 呼び出し直後に1回取得し、以後intervalMs間隔でポーリングする */
export function startPolling(intervalMs: number = 20000): void {
  stopPolling();
  void fetchTargets();
  intervalId = setInterval(() => {
    void fetchTargets();
  }, intervalMs);
}

export function stopPolling(): void {
  if (intervalId !== undefined) {
    clearInterval(intervalId);
    intervalId = undefined;
  }
}
