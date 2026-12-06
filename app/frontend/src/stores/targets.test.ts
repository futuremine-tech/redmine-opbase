// targets ストアの単体テスト
// 対応要件: OPB-REQ-F0503
//
// targets.ts の想定する公開API（STEP4実装の仕様）:
//   - `targets`: Svelte store。GET /api/targets のレスポンス（配列）をそのまま保持する
//   - `startPolling(intervalMs = 20000)`: 呼び出し直後に1回 GET /api/targets を実行し、
//     以後 intervalMs 間隔で繰り返しポーリングする（`basePath()` でURLを解決、
//     `credentials: "include"` でセッションcookieを送信する）
//   - `stopPolling()`: ポーリングを停止する
//   - レスポンスが `ok !== true` の場合は `targets` を空配列にする
//
// GET /api/targets のレスポンス1件分の想定フィールド（TargetRegistry + TargetState を結合したもの、
// backendのPydanticフィールド名（snake_case）をそのままJSONとして受け取る想定）:
//   { id, host_id, display_name, description: string|null,
//     image: string|null, target_image_tag: string|null, runtime_state: "running"|"stopped"|"unknown" }
// （2026-09-01: `locality`廃止、16-DESIGN-locality-removal.md参照）

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";

vi.mock("./session", () => ({
  basePath: () => "/opbase",
  notifySessionExpired: vi.fn(),
}));

import { startPolling, stopPolling, targets } from "./targets";
import { notifySessionExpired } from "./session";

const sampleTargets = [
  {
    id: "target-1",
    host_id: "host-a",
    display_name: "Instance A",
    description: "本番環境",
    image: "redmine",
    target_image_tag: "5.1",
    runtime_state: "running",
  },
  {
    id: "target-2",
    host_id: "host-b",
    display_name: "Instance B",
    description: null,
    image: "redmine",
    target_image_tag: "5.0",
    runtime_state: "unknown",
  },
];

describe("stores/targets", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => sampleTargets,
      }),
    );
  });

  afterEach(() => {
    stopPolling();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.mocked(notifySessionExpired).mockClear();
  });

  it("OPB-REQ-F0503: startPollingを呼ぶと即座にGET /api/targetsを呼びtargetsストアへ反映する", async () => {
    startPolling();

    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/targets",
      expect.objectContaining({ credentials: "include" }),
    );
    await vi.waitFor(() => expect(get(targets)).toEqual(sampleTargets));
  });

  it("OPB-REQ-F0503: 指定した間隔(intervalMs)で定期的に再取得する", async () => {
    vi.useFakeTimers();

    startPolling(20000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(20000);
    expect(fetch).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(20000);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it("OPB-REQ-F0503: stopPollingを呼ぶと以降は再取得されない", async () => {
    vi.useFakeTimers();

    startPolling(20000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    stopPolling();
    await vi.advanceTimersByTimeAsync(60000);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("応答が異常(ok=false)の場合はtargetsストアを空配列にする", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        json: async () => ({}),
      }),
    );

    startPolling();

    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(get(targets)).toEqual([]));
  });

  it("OPB-REQ-F0409, 19-DESIGN-header-and-auth-events.md: 応答が401の場合" +
    "notifySessionExpired()を呼ぶ（セッション切断検知）", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: false, status: 401, json: async () => ({}) }),
    );

    startPolling();

    await vi.waitFor(() => expect(notifySessionExpired).toHaveBeenCalledOnce());
  });
});
