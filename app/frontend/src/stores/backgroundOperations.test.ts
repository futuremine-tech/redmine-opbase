// backgroundOperations ストアの単体テスト
// 対応要件: OPB-REQ-F0701〜F0709
//
// backgroundOperations.ts の想定する公開API（STEP4実装の仕様、
// 15-DESIGN-instance-provisioning.md「3. インターフェース設計」・20-DESIGN-INTERNAL.md
// 「#### frontend」節参照。design_log.md 2026-08-29 17:30エントリ——provisioning専用の
// 名前からGET /api/operations/statusへ汎用化した経緯——参照。旧称stores/provisioning.ts）:
//   - `operations`: writable相当のstore。GET /api/operations/statusの生レスポンス
//     （{"provisioning": {...}}、将来別キーが増える想定）をそのまま保持する
//   - `provisioning`: `operations`から`data.provisioning`を取り出す派生store
//   - `startPolling(intervalMs = 5000)`: 呼び出し直後に1回GET /api/operations/statusを
//     実行し、以後intervalMs間隔で繰り返しポーリングする。targets.tsと異なり、
//     コンポーネントのonMount/onDestroyには紐づけない想定（App.svelteのrestoreSession
//     成功後に一度だけ呼ばれ、ログアウトまで継続する）
//   - `stopPolling()`: ポーリングを停止する
//   - `start(formInput)`: POST /api/provisioning/startを呼ぶ
//   - `cancel()`: POST /api/provisioning/cancelを呼ぶ
//   - `discard()`: POST /api/provisioning/discardを呼ぶ（旧clear()の改称、
//     18-DESIGN-provisioning-failure-recovery.md参照。cancel()と同様、呼び出し後の
//     即時フェッチは行わず既定のポーリング間隔に委ねる）
//   - `keep()`: POST /api/provisioning/keepを呼ぶ（新設）
//   - `acknowledgeCompletion()`: 「OK」押下時、ローカルの表示状態をidle相当へリセットする
//     （サーバーへの問い合わせは行わない想定）

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";

vi.mock("./session", () => ({
  basePath: () => "/opbase",
  notifySessionExpired: vi.fn(),
}));

import {
  operations,
  provisioning,
  startPolling,
  stopPolling,
  start,
  cancel,
  discard,
  keep,
  fetchOperations,
  acknowledgeCompletion,
} from "./backgroundOperations";
import { currentView } from "./currentView";
import { notifySessionExpired } from "./session";

const runningResponse = {
  provisioning: {
    status: "running",
    steps: [{ name: "init", state: "done" }],
    message: null,
  },
};

describe("stores/backgroundOperations", () => {
  beforeEach(() => {
    currentView.set("home");
    // succeededDismissedはoperationsの状態遷移（succeeded以外への変化）でのみリセットされる
    // 内部状態のため、前のテストがsucceededのまま終わっているとテスト間で漏れる。実機では
    // 常にoperations={}（idle相当）からポーリングが始まるため発生しないが、テスト分離のため
    // 明示的にリセットしておく。
    operations.set({});
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => runningResponse,
      }),
    );
  });

  afterEach(() => {
    stopPolling();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.mocked(notifySessionExpired).mockClear();
  });

  it("OPB-REQ-F0704: startPollingを呼ぶと即座にGET /api/operations/statusを呼ぶ", async () => {
    startPolling();

    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/operations/status",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("OPB-REQ-F0704: 既定5秒間隔で定期的に再取得する", async () => {
    vi.useFakeTimers();

    startPolling();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(5000);
    expect(fetch).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(5000);
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it("OPB-REQ-F0704: stopPollingを呼ぶまでコンポーネントのライフサイクルに依存せず継続する" +
    "（本テストはコンポーネントを一切render()せず、ストア単体の呼び出しのみで完結する" +
    "——すなわちどのコンポーネントのマウント/アンマウントにも紐づいていないことの直接証明）",
    async () => {
      vi.useFakeTimers();

      startPolling();
      await vi.advanceTimersByTimeAsync(0);
      await vi.advanceTimersByTimeAsync(60000);
      expect(fetch).toHaveBeenCalledTimes(13); // 初回1回 + 5秒×12回

      stopPolling();
      await vi.advanceTimersByTimeAsync(60000);
      expect(fetch).toHaveBeenCalledTimes(13);
    });

  it("OPB-REQ-F0704: provisioning派生storeがGET /api/operations/statusの" +
    "data.provisioningと一致する", async () => {
    startPolling();

    await vi.waitFor(() => expect(get(operations)).toEqual(runningResponse));
    expect(get(provisioning)).toEqual(runningResponse.provisioning);
  });

  it("ジョブが無い場合（idle）もprovisioning派生storeが正しく反映される", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ provisioning: { status: "idle" } }),
      }),
    );

    startPolling();

    await vi.waitFor(() => expect(get(provisioning)).toEqual({ status: "idle" }));
  });

  it("OPB-REQ-F0703: start()がPOST /api/provisioning/startをフォーム入力とともに呼ぶ", async () => {
    const formInput = {
      host_id: "host-a",
      product: "redmine",
      base_image: "library/redmine:6.1.4",
      relative_url_root: "/redmine-foo",
      include_solidqueue_plugin: false,
      display_name: "新規Redmine",
      description: null,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ status: "running", job_id: "job-1" }),
      }),
    );

    await start(formInput);

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/provisioning/start",
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        body: JSON.stringify(formInput),
      }),
    );
  });

  it("OPB-REQ-F0705: cancel()がPOST /api/provisioning/cancelを呼ぶ", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "cancelled" }) }),
    );

    await cancel();

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/provisioning/cancel",
      expect.objectContaining({ method: "POST", credentials: "include" }),
    );
  });

  it("OPB-REQ-F0704, 2026-09-01追加: fetchOperations()が公開され、単独で" +
    "GET /api/operations/statusを1回呼びoperationsストアを更新する（startPollingを" +
    "呼ばずに、start()成功直後の即時再取得のためだけに呼べること）", async () => {
    await fetchOperations();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/operations/status",
      expect.objectContaining({ credentials: "include" }),
    );
    expect(get(operations)).toEqual(runningResponse);
  });

  it("OPB-REQ-F0706: discard()がPOST /api/provisioning/discardを呼ぶ", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "idle" }) }),
    );

    await discard();

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/provisioning/discard",
      expect.objectContaining({ method: "POST", credentials: "include" }),
    );
  });

  it("OPB-REQ-F0711: keep()がPOST /api/provisioning/keepを呼ぶ", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "idle" }) }),
    );

    await keep();

    expect(fetch).toHaveBeenCalledWith(
      "/opbase/api/provisioning/keep",
      expect.objectContaining({ method: "POST", credentials: "include" }),
    );
  });

  it("OPB-REQ-F0704: 完了の瞬間に新規作成画面を表示していなかった場合" +
    "（currentViewが'instanceCreate'以外）、provisioningストアはsucceededを経由せず" +
    "直ちにidleを返す（次に「新規作成」を選択した際は未開始状態を表示するため）", async () => {
    currentView.set("home");
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce({ ok: true, json: async () => runningResponse })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            provisioning: {
              status: "succeeded",
              steps: [{ name: "init", state: "done" }],
              message: null,
              result: {
                display_name: "新規Redmine",
                host_id: "host-a",
                product: "redmine",
                version: "6.1.4",
                url: "http://host-a.example.com/redmine-foo",
              },
            },
          }),
        }),
    );

    startPolling();
    await vi.advanceTimersByTimeAsync(0);
    expect(get(provisioning).status).toBe("running");

    await vi.advanceTimersByTimeAsync(5000);
    expect(get(operations).provisioning?.status).toBe("succeeded");
    expect(get(provisioning).status).toBe("idle");
  });

  it("OPB-REQ-F0704: 新規作成画面を表示中に完了した場合はsucceeded表示のままだが、" +
    "「OK」を押さずに他画面へ遷移すると、以後provisioningストアはidleを返す", async () => {
    currentView.set("instanceCreate");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          provisioning: {
            status: "succeeded",
            steps: [{ name: "init", state: "done" }],
            message: null,
            result: {
              display_name: "新規Redmine",
              host_id: "host-a",
              product: "redmine",
              version: "6.1.4",
              url: "http://host-a.example.com/redmine-foo",
            },
          },
        }),
      }),
    );

    startPolling();
    await vi.waitFor(() => expect(get(provisioning).status).toBe("succeeded"));

    currentView.set("home");
    expect(get(provisioning).status).toBe("idle");
  });

  it("OPB-REQ-F0704改訂（#20）: publish_warning=trueの場合、新規作成画面を表示して" +
    "いなくても（currentViewが'instanceCreate'以外でも）succeeded表示を自動dismissしない", async () => {
    currentView.set("home");
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce({ ok: true, json: async () => runningResponse })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            provisioning: {
              status: "succeeded",
              steps: [{ name: "init", state: "done" }],
              message: "公開設定は手作業で行う必要があります",
              publish_warning: true,
              result: {
                display_name: "新規Redmine",
                host_id: "host-a",
                product: "redmine",
                version: "6.1.4",
                url: "http://host-a.example.com/redmine-foo",
              },
            },
          }),
        }),
    );

    startPolling();
    await vi.advanceTimersByTimeAsync(0);
    expect(get(provisioning).status).toBe("running");

    await vi.advanceTimersByTimeAsync(5000);
    expect(get(provisioning).status).toBe("succeeded");
  });

  it("OPB-REQ-F0704改訂（#20）: publish_warning=falseの場合は既存どおり自動dismissする" +
    "（回帰確認）", async () => {
    currentView.set("home");
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce({ ok: true, json: async () => runningResponse })
        .mockResolvedValueOnce({
          ok: true,
          json: async () => ({
            provisioning: {
              status: "succeeded",
              steps: [{ name: "init", state: "done" }],
              message: null,
              publish_warning: false,
              result: {
                display_name: "新規Redmine",
                host_id: "host-a",
                product: "redmine",
                version: "6.1.4",
                url: "http://host-a.example.com/redmine-foo",
              },
            },
          }),
        }),
    );

    startPolling();
    await vi.advanceTimersByTimeAsync(0);
    expect(get(provisioning).status).toBe("running");

    await vi.advanceTimersByTimeAsync(5000);
    expect(get(provisioning).status).toBe("idle");
  });

  it("OPB-REQ-F0704: acknowledgeCompletion()を経由しても、直前のsucceeded確認と" +
    "同様にidleへ戻る（回帰防止）", async () => {
    currentView.set("instanceCreate");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          provisioning: {
            status: "succeeded",
            steps: [{ name: "init", state: "done" }],
            message: null,
          },
        }),
      }),
    );

    startPolling();
    await vi.waitFor(() => expect(get(provisioning).status).toBe("succeeded"));

    acknowledgeCompletion();
    expect(get(provisioning).status).toBe("idle");
  });

  it("OPB-REQ-F0409, 19-DESIGN-header-and-auth-events.md: fetchOperations()が401を" +
    "受け取るとnotifySessionExpired()を呼ぶ（セッション切断検知）", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: false, status: 401, json: async () => ({}) }),
    );

    await fetchOperations();

    expect(notifySessionExpired).toHaveBeenCalledOnce();
  });
});

// プラグインの反映（1G-DESIGN-plugin-management.md 8節）:
//   - `pluginReflect`: `operations`から`data.plugin_reflect`を取り出す派生store（無ければidle）。
//     新規作成と異なり、表示の確認（OK・閉じる）はbackendへ伝える（acknowledge）
//   - `cancelPluginReflect()`: POST /api/plugin-reflect/cancel
//   - `acknowledgePluginReflect()`: POST /api/plugin-reflect/acknowledge の後、
//     GET /api/operations/status を1回取り直す（次のポーリングを待たずに表示を戻すため）
describe("stores/backgroundOperations: pluginReflect", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    operations.set({});
  });

  it("OPB-REQ-F0812: operationsのplugin_reflectを取り出す", async () => {
    const { pluginReflect } = await import("./backgroundOperations");
    const job = {
      status: "running",
      target_id: "primary",
      steps: [{ name: "docker compose build", state: "in_progress", rollback: false }],
    };
    operations.set({ provisioning: { status: "idle" }, plugin_reflect: job } as never);
    expect(get(pluginReflect)).toEqual(job);
  });

  it("OPB-REQ-F0812: plugin_reflectが無ければidle", async () => {
    const { pluginReflect } = await import("./backgroundOperations");
    operations.set({ provisioning: { status: "idle" } });
    expect(get(pluginReflect)).toEqual({ status: "idle" });
  });

  it("OPB-REQ-F0814: cancelPluginReflect()はPOST /api/plugin-reflect/cancelを呼ぶ", async () => {
    const { cancelPluginReflect } = await import("./backgroundOperations");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) }));

    await cancelPluginReflect();

    const [url, options] = vi.mocked(fetch).mock.calls[0];
    expect(String(url)).toBe("/opbase/api/plugin-reflect/cancel");
    expect(options).toMatchObject({ method: "POST", credentials: "include" });
  });

  it("OPB-REQ-F0812: acknowledgePluginReflect()はPOSTの後に状態を取り直し、idleへ戻す", async () => {
    const { acknowledgePluginReflect, pluginReflect } = await import("./backgroundOperations");
    operations.set({ plugin_reflect: { status: "succeeded", target_id: "primary" } } as never);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => ({
        ok: true,
        status: 200,
        json: async () =>
          String(url).endsWith("/api/operations/status")
            ? { provisioning: { status: "idle" }, plugin_reflect: { status: "idle" } }
            : {},
      })),
    );

    await acknowledgePluginReflect();

    const calls = vi.mocked(fetch).mock.calls.map(([url, options]) => [String(url), options?.method]);
    expect(calls[0]).toEqual(["/opbase/api/plugin-reflect/acknowledge", "POST"]);
    expect(calls[1][0]).toBe("/opbase/api/operations/status");
    expect(get(pluginReflect)).toEqual({ status: "idle" });
  });
});
