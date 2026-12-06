// events ストアの単体テスト
// 対応要件: OPB-REQ-F0512, F0513, F0521
//
// events.ts の想定する公開API（STEP4実装の仕様。14-DESIGN-event-monitoring.md「3. インター
// フェース設計」のGET /api/eventsクエリパラメータ、20-DESIGN-INTERNAL.md「内部設計（追加5）」
// stores/events.ts節を踏まえ、STEP3のテスト作成時点でtargets.tsとの整合を保ちつつ確定した
// 詳細仕様）:
//   - `events`: Svelte store。GET /api/events のレスポンス（配列）をそのまま保持する
//   - `fetchEvents(params: EventQueryParams = {})`: `params`（host/instance/type/severity/
//     order/limitのうち指定されたものだけ）からクエリ文字列を組み立て、
//     `${basePath()}/api/events`（+ クエリ文字列があれば`?...`）へGETする
//     （`credentials: "include"`でセッションcookieを送信、targets.tsと同じ流儀）。
//     クエリ文字列は host, instance, type, severity, order, limit の順（14-DESIGNのAPI表の
//     列順）でURLSearchParamsへ積む。値が`undefined`/`null`のキーはクエリに含めない。
//     応答が`ok !== true`の場合は`events`ストアを空配列にする。
//     呼び出しごとに`params`を内部で記憶し、以後startPollingのインターバルが発火するたびに
//     直近に記憶した`params`で再取得する（フィルタ・ソート・ホスト変更時「即時再取得し、以後は
//     その条件のままポーリングを継続する」という14-DESIGNの要求を満たすための挙動）。
//   - `startPolling(intervalMs = 20000)`: 呼び出し直後に直近の（未指定なら`{}`の）paramsで
//     1回GETし、以後intervalMs間隔で、その時点で記憶されているparamsを使って繰り返しポーリング
//     する
//   - `stopPolling()`: ポーリングを停止する
//
// GET /api/events のレスポンス1件分の想定フィールド（events/models.pyのEventデータクラスを
// そのままJSONとして受け取る想定、backendのsnake_caseフィールド名のまま）:
//   { id, occurred_at, host_id, instance_key, instance_display_name,
//     event_type: "system_log"|"redmine_log"|"auth"|"resource_threshold"|"container"|"process"|
//                 "job"|"monitoring_error",
//     severity: "info"|"warning"|"critical", message, detail }

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";

vi.mock("./session", () => ({
  basePath: () => "/opbase",
  notifySessionExpired: vi.fn(),
}));

import { events, fetchEvents, startPolling, stopPolling } from "./events";
import { notifySessionExpired } from "./session";

const sampleEvents = [
  {
    id: 1,
    occurred_at: "2026-08-25T09:00:00+09:00",
    host_id: "host-a",
    instance_key: "target-1",
    instance_display_name: "Instance A",
    event_type: "container",
    severity: "critical",
    message: "コンテナが停止しました",
    detail: null,
  },
  {
    id: 2,
    occurred_at: "2026-08-25T08:00:00+09:00",
    host_id: "host-a",
    instance_key: "target-1",
    instance_display_name: "Instance A",
    event_type: "resource_threshold",
    severity: "warning",
    message: "CPU使用率が95%を超過しました",
    detail: null,
  },
];

describe("stores/events", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => sampleEvents,
      }),
    );
  });

  afterEach(() => {
    stopPolling();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.mocked(notifySessionExpired).mockClear();
  });

  it("OPB-REQ-F0409, 19-DESIGN-header-and-auth-events.md: fetchEventsが401を受け取ると" +
    "notifySessionExpired()を呼ぶ（セッション切断検知）", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: false, status: 401, json: async () => ({}) }),
    );

    await fetchEvents();

    expect(notifySessionExpired).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0513: fetchEventsはparamsからクエリ文字列を組み立ててGET /api/eventsを呼ぶ", async () => {
    await fetchEvents({
      host: "host-a",
      instance: "target-1",
      type: "container",
      severity: "critical",
      order: "asc",
      limit: 100,
    });

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/events?host=host-a&instance=target-1&type=container&severity=critical&order=asc&limit=100",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("未指定のフィールドはクエリ文字列に含まれない", async () => {
    await fetchEvents({ severity: "critical" });

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/events?severity=critical",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("paramsが空の場合はクエリ文字列無しでGET /api/eventsを呼ぶ", async () => {
    await fetchEvents({});

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/events",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("応答が正常な場合、eventsストアへレスポンスをそのまま反映する", async () => {
    await fetchEvents({});
    expect(get(events)).toEqual(sampleEvents);
  });

  it("応答が異常(ok=false)の場合はeventsストアを空配列にする", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        json: async () => ({}),
      }),
    );

    await fetchEvents({});
    expect(get(events)).toEqual([]);
  });

  it("OPB-REQ-F0512, F0513: startPollingを呼ぶと即座にGET /api/eventsを呼びeventsストアへ反映する", async () => {
    startPolling();

    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/events",
      expect.objectContaining({ credentials: "include" }),
    );
    await vi.waitFor(() => expect(get(events)).toEqual(sampleEvents));
  });

  it("OPB-REQ-F0521: 指定した間隔(intervalMs)で定期的に再取得する", async () => {
    vi.useFakeTimers();

    startPolling(20000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(20000);
    expect(fetch).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(20000);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it("stopPollingを呼ぶと以降は再取得されない", async () => {
    vi.useFakeTimers();

    startPolling(20000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    stopPolling();
    await vi.advanceTimersByTimeAsync(60000);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it(
    "OPB-REQ-F0512, F0513, F0521: フィルタ・ソート・ホストいずれかが変わった場合、即時再取得し、" +
      "以後はその条件のままポーリングを継続する",
    async () => {
      vi.useFakeTimers();

      startPolling(20000);
      await vi.advanceTimersByTimeAsync(0);
      expect(fetch).toHaveBeenCalledTimes(1);
      expect(fetch).toHaveBeenNthCalledWith(
        1,
        "/opbase/api/events",
        expect.objectContaining({ credentials: "include" }),
      );

      // フィルタ変更（severity=critical）。即時再取得される。
      await fetchEvents({ severity: "critical" });
      expect(fetch).toHaveBeenCalledTimes(2);
      expect(fetch).toHaveBeenNthCalledWith(
        2,
        "/opbase/api/events?severity=critical",
        expect.objectContaining({ credentials: "include" }),
      );

      // 以後のポーリングも、変更後の条件（severity=critical）を維持したまま実行される。
      await vi.advanceTimersByTimeAsync(20000);
      expect(fetch).toHaveBeenCalledTimes(3);
      expect(fetch).toHaveBeenNthCalledWith(
        3,
        "/opbase/api/events?severity=critical",
        expect.objectContaining({ credentials: "include" }),
      );
    },
  );
});
