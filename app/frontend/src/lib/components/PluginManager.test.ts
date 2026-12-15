// PluginManager の単体テスト
// 対応要件: OPB-REQ-F0810, F0811, F0812, F0813, F0814, F0815, F0819
//
// PluginManager.svelte（1G-DESIGN-plugin-management.md 2.2節〜2.4節・8節）の想定する仕様
// （STEP4実装の仕様）:
//   - props: `targetId`・`displayName`・`hostId`・`plugins`（導入済み。{name, source, ref}[] | null）・
//     `wasRunning`（稼働中か）、コールバック`onReservationsChange(count)`（予約件数の変化）・
//     `onReflectFinished()`（成功の「OK」の後。呼び出し元が導入済み一覧を取り直す）
//   - マウント時に GET /api/targets/{targetId}/plugin-reservations を呼ぶ
//   - 導入済みプラグイン: 行は`data-testid="installed-plugin"`。名前と、sourceがhttps://で
//     始まればリンク・それ以外はテキスト、sourceがnullなら「[手動配置]」。各行の「削除予約」
//     ボタンで POST .../plugin-reservations/delete {name}。削除を予約済みの行は
//     `data-testid="reserved-badge"`（「削除」）・取り消し線（line-through）で、ボタンを無効化。
//     追加・更新を予約済みの行には「更新」バッジを付ける
//   - 追加・更新の入力: 「git URL」「ref」「名前」（label）。名前のplaceholderはURLから決めた名前。
//     入力中に`data-testid="reserve-kind"`（「追加」/「更新」）と説明文を表示する。規則に合わない
//     入力は`data-testid="url-error"`・`name-error`・`ref-error`を表示し「予約に追加」を無効化
//     する。「予約に追加」で POST .../plugin-reservations {url, ref, name}（ref・名前は空なら
//     null）。成功したら入力を空にする。400 invalid_inputの`fields`も各欄のエラーとして表示する
//   - 予約（未反映）: 行は`data-testid="reservation"`（種別バッジ・名前・URL（ref））。「取消」で
//     DELETE .../plugin-reservations/{name}、「すべて取り消す」で DELETE .../plugin-reservations。
//     予約0件では「すべて取り消す」「反映」を無効化する
//   - 「反映」で確認ダイアログ（role="dialog"、見出し「反映の確認」、予約の一覧、稼働中/停止中の
//     説明、所要時間の目安）。「実行」で POST .../plugin-reflect {force_discard_backup: false}。
//     200なら GET /api/operations/status を取り直す
//   - 409 backup_exists: 残存バックアップのダイアログ（「前回のバックアップが残っています」、
//     display_name・host_id・created_at）。「バックアップを削除して続行」で
//     force_discard_backup: true を付けて再要求、「今回は反映しない」で閉じる（予約は保持）
//   - 400 preflight_failed（message）・409 job_running・operation_in_progress・
//     400 no_reservations: 予約区画の上の`data-testid="reflect-error"`に理由を表示する
//   - pluginReflectストアのジョブが表示中のインスタンス（target_id一致）で、status≠idleの間は、
//     予約区画の代わりに PluginReflectProgress を表示する

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/svelte";

vi.mock("../../stores/session", () => ({
  basePath: () => "/opbase",
  notifySessionExpired: vi.fn(),
}));

import PluginManager from "./PluginManager.svelte";
import { operations } from "../../stores/backgroundOperations";

const BASE = "/opbase/api/targets/primary";
const URL_AGILE = "https://github.com/example/redmine_agile.git";

type Reply = { status?: number; body: unknown };
type Route = (method: string, url: string, body: unknown) => Reply | undefined;

let reservations: unknown[];
let routes: Route[];

function installFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      for (const route of routes) {
        const reply = route(method, url, body);
        if (reply) {
          const status = reply.status ?? 200;
          return { ok: status < 400, status, json: async () => reply.body };
        }
      }
      if (url === `${BASE}/plugin-reservations` && method === "GET") {
        return { ok: true, status: 200, json: async () => ({ reservations }) };
      }
      if (url.endsWith("/api/operations/status")) {
        return { ok: true, status: 200, json: async () => ({ provisioning: { status: "idle" } }) };
      }
      return { ok: true, status: 200, json: async () => ({ reservations }) };
    }),
  );
}

function calls(): [string, string, unknown][] {
  return vi.mocked(fetch).mock.calls.map(([url, init]) => [
    ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase(),
    String(url),
    (init as RequestInit | undefined)?.body ? JSON.parse(String((init as RequestInit).body)) : undefined,
  ]);
}

const plugins = [
  { name: "bar", source: "https://github.com/example/bar.git", ref: "v1.0.0" },
  { name: "manual_one", source: null, ref: null },
  { name: "odd", source: "javascript:alert(1)", ref: null },
];

function renderManager(overrides: Record<string, unknown> = {}) {
  return render(PluginManager, {
    targetId: "primary",
    displayName: "本番Redmine",
    hostId: "redmine-host-1",
    plugins,
    wasRunning: true,
    ...overrides,
  });
}

beforeEach(() => {
  reservations = [];
  routes = [];
  operations.set({});
  installFetch();
});

afterEach(() => {
  vi.unstubAllGlobals();
  operations.set({});
});

describe("PluginManager: 導入済みプラグイン", () => {
  it("OPB-REQ-F0810: マウント時に予約の一覧を取得する", async () => {
    renderManager();
    await waitFor(() => expect(calls()).toContainEqual(["GET", `${BASE}/plugin-reservations`, undefined]));
  });

  it("OPB-REQ-F0810: 導入済みを表示し、https://のsourceだけをリンクにする", async () => {
    renderManager();
    const rows = await screen.findAllByTestId("installed-plugin");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByRole("link")).toHaveAttribute("href", "https://github.com/example/bar.git");
    expect(within(rows[1]).getByText("[手動配置]")).toBeInTheDocument();
    expect(within(rows[2]).queryByRole("link")).not.toBeInTheDocument();
    expect(within(rows[2]).getByText("javascript:alert(1)")).toBeInTheDocument();
  });

  it("OPB-REQ-F0810: 「削除予約」で削除を予約し、行に削除バッジ・取り消し線を付けボタンを無効化する", async () => {
    const onReservationsChange = vi.fn();
    routes.push((method, url, body) => {
      if (method === "POST" && url === `${BASE}/plugin-reservations/delete`) {
        reservations = [{ kind: "delete", name: (body as { name: string }).name, url: null, ref: null }];
        return { body: { reservations } };
      }
      return undefined;
    });
    renderManager({ onReservationsChange });
    const rows = await screen.findAllByTestId("installed-plugin");

    await fireEvent.click(within(rows[1]).getByRole("button", { name: "削除予約" }));

    await waitFor(() =>
      expect(calls()).toContainEqual(["POST", `${BASE}/plugin-reservations/delete`, { name: "manual_one" }]),
    );
    const row = (await screen.findAllByTestId("installed-plugin"))[1];
    await waitFor(() => expect(within(row).getByTestId("reserved-badge")).toHaveTextContent("削除"));
    expect(row.querySelector(".line-through")).not.toBeNull();
    expect(within(row).getByRole("button", { name: "削除予約" })).toBeDisabled();
    expect(onReservationsChange).toHaveBeenLastCalledWith(1);
  });
});

describe("PluginManager: 追加・更新の予約", () => {
  it("OPB-REQ-F0810: URLから名前を決めてplaceholderに表示し、導入済みに無ければ「追加」と判定する", async () => {
    renderManager();
    await fireEvent.input(await screen.findByLabelText("git URL"), { target: { value: URL_AGILE } });

    expect(screen.getByLabelText("名前")).toHaveAttribute("placeholder", "redmine_agile");
    expect(screen.getByTestId("reserve-kind")).toHaveTextContent("追加");
    expect(screen.getByText(/『redmine_agile』として新しく追加します/)).toBeInTheDocument();
  });

  it("OPB-REQ-F0810: 名前が導入済み（[手動配置]を含む）と一致すれば「更新」と判定する", async () => {
    renderManager();
    await fireEvent.input(await screen.findByLabelText("git URL"), { target: { value: URL_AGILE } });
    await fireEvent.input(screen.getByLabelText("名前"), { target: { value: "manual_one" } });

    expect(screen.getByTestId("reserve-kind")).toHaveTextContent("更新");
    expect(screen.getByText(/既存の『manual_one』を、入力したURL・refの内容で置き換えます/)).toBeInTheDocument();
  });

  it.each([
    ["git URL", "aaaaa", "url-error"],
    ["git URL", "http://github.com/example/x.git", "url-error"],
    ["ref", "-b", "ref-error"],
    ["名前", "../etc", "name-error"],
  ])("OPB-REQ-F0810 異常系: %s=%s は入力エラーを表示し「予約に追加」を無効化する", async (label, value, testId) => {
    renderManager();
    await fireEvent.input(await screen.findByLabelText("git URL"), { target: { value: URL_AGILE } });
    await fireEvent.input(screen.getByLabelText(label), { target: { value } });

    expect(screen.getByTestId(testId)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "予約に追加" })).toBeDisabled();
  });

  it("OPB-REQ-F0810: URLが空の間は「予約に追加」を無効化する", async () => {
    renderManager();
    expect(await screen.findByRole("button", { name: "予約に追加" })).toBeDisabled();
  });

  it("OPB-REQ-F0810: 「予約に追加」でPOSTし、一覧を更新して入力を空にする", async () => {
    routes.push((method, url) => {
      if (method === "POST" && url === `${BASE}/plugin-reservations`) {
        reservations = [{ kind: "add", name: "redmine_agile", url: URL_AGILE, ref: "v1.0.0" }];
        return { body: { reservations } };
      }
      return undefined;
    });
    renderManager();
    await fireEvent.input(await screen.findByLabelText("git URL"), { target: { value: URL_AGILE } });
    await fireEvent.input(screen.getByLabelText("ref"), { target: { value: "v1.0.0" } });
    await fireEvent.click(screen.getByRole("button", { name: "予約に追加" }));

    await waitFor(() =>
      expect(calls()).toContainEqual([
        "POST",
        `${BASE}/plugin-reservations`,
        { url: URL_AGILE, ref: "v1.0.0", name: null },
      ]),
    );
    const rows = await screen.findAllByTestId("reservation");
    expect(rows[0]).toHaveTextContent("redmine_agile");
    expect(rows[0]).toHaveTextContent("追加");
    expect(screen.getByLabelText("git URL")).toHaveValue("");
  });

  it("OPB-REQ-F0810 異常系: サーバーの400 invalid_inputを各欄のエラーとして表示する", async () => {
    routes.push((method, url) =>
      method === "POST" && url === `${BASE}/plugin-reservations`
        ? { status: 400, body: { error: "invalid_input", fields: { url: "サーバー側で拒否しました" } } }
        : undefined,
    );
    renderManager();
    await fireEvent.input(await screen.findByLabelText("git URL"), { target: { value: URL_AGILE } });
    await fireEvent.click(screen.getByRole("button", { name: "予約に追加" }));

    expect(await screen.findByTestId("url-error")).toHaveTextContent("サーバー側で拒否しました");
  });
});

describe("PluginManager: 予約（未反映）", () => {
  it("OPB-REQ-F0810: 予約の一覧を種別バッジ付きで表示し、説明文を出す", async () => {
    reservations = [
      { kind: "delete", name: "bar", url: null, ref: null },
      { kind: "update", name: "manual_one", url: URL_AGILE, ref: "main" },
    ];
    renderManager();
    const rows = await screen.findAllByTestId("reservation");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("削除");
    expect(rows[1]).toHaveTextContent("更新");
    expect(rows[1]).toHaveTextContent("main");
    expect(screen.getByText(/予約の時点ではインスタンスに何も変更は加わりません/)).toBeInTheDocument();
  });

  it("OPB-REQ-F0810: 「取消」でDELETEする", async () => {
    reservations = [{ kind: "delete", name: "bar", url: null, ref: null }];
    renderManager();
    const row = (await screen.findAllByTestId("reservation"))[0];
    await fireEvent.click(within(row).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(calls()).toContainEqual(["DELETE", `${BASE}/plugin-reservations/bar`, undefined]));
  });

  it("OPB-REQ-F0810: 「すべて取り消す」でDELETEする", async () => {
    reservations = [{ kind: "delete", name: "bar", url: null, ref: null }];
    renderManager();
    await screen.findAllByTestId("reservation");
    await fireEvent.click(screen.getByRole("button", { name: "すべて取り消す" }));
    await waitFor(() => expect(calls()).toContainEqual(["DELETE", `${BASE}/plugin-reservations`, undefined]));
  });

  it("OPB-REQ-F0811 境界値: 予約0件では「すべて取り消す」「反映」を無効化する", async () => {
    renderManager();
    await waitFor(() => expect(calls().length).toBeGreaterThan(0));
    expect(await screen.findByRole("button", { name: "反映" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "すべて取り消す" })).toBeDisabled();
  });
});

describe("PluginManager: 反映", () => {
  beforeEach(() => {
    reservations = [{ kind: "delete", name: "bar", url: null, ref: null }];
  });

  async function openConfirm() {
    await screen.findAllByTestId("reservation");
    await fireEvent.click(screen.getByRole("button", { name: "反映" }));
    return screen.getByRole("dialog");
  }

  it("OPB-REQ-F0811: 稼働中のインスタンスの確認ダイアログ", async () => {
    renderManager({ wasRunning: true });
    const dialog = await openConfirm();
    expect(within(dialog).getByText("反映の確認")).toBeInTheDocument();
    expect(dialog).toHaveTextContent("bar");
    expect(dialog).toHaveTextContent("このインスタンスは稼働中です");
    expect(dialog).toHaveTextContent("数分〜十数分");
  });

  it("OPB-REQ-F0811: 停止中のインスタンスの確認ダイアログ", async () => {
    renderManager({ wasRunning: false });
    const dialog = await openConfirm();
    expect(dialog).toHaveTextContent("このインスタンスは停止中です。反映が成功しても停止したままです。");
  });

  it("OPB-REQ-F0811: 「キャンセル」では開始しない", async () => {
    renderManager();
    const dialog = await openConfirm();
    await fireEvent.click(within(dialog).getByRole("button", { name: "キャンセル" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls().some(([m, u]) => m === "POST" && u.endsWith("/plugin-reflect"))).toBe(false);
  });

  it("OPB-REQ-F0812: 「実行」で開始し、状態を取り直す", async () => {
    routes.push((method, url) =>
      method === "POST" && url === `${BASE}/plugin-reflect` ? { body: { status: "running" } } : undefined,
    );
    renderManager();
    const dialog = await openConfirm();
    await fireEvent.click(within(dialog).getByRole("button", { name: "実行" }));

    await waitFor(() =>
      expect(calls()).toContainEqual(["POST", `${BASE}/plugin-reflect`, { force_discard_backup: false }]),
    );
    await waitFor(() => expect(calls().some(([, u]) => u === "/opbase/api/operations/status")).toBe(true));
  });

  it("OPB-REQ-F0819: 残存バックアップがあればダイアログを出し、「バックアップを削除して続行」で再要求する", async () => {
    let attempts = 0;
    routes.push((method, url, body) => {
      if (method === "POST" && url === `${BASE}/plugin-reflect`) {
        attempts += 1;
        if (!(body as { force_discard_backup: boolean }).force_discard_backup) {
          return {
            status: 409,
            body: {
              error: "backup_exists",
              backup: { display_name: "old-instance", host_id: "redmine-host-2", created_at: "2026-12-08T03:21:00Z" },
            },
          };
        }
        return { body: { status: "running" } };
      }
      return undefined;
    });
    renderManager();
    await fireEvent.click(within(await openConfirm()).getByRole("button", { name: "実行" }));

    const residual = await screen.findByRole("dialog", { name: /前回のバックアップが残っています/ });
    expect(residual).toHaveTextContent("old-instance");
    expect(residual).toHaveTextContent("redmine-host-2");
    await fireEvent.click(within(residual).getByRole("button", { name: "バックアップを削除して続行" }));

    await waitFor(() =>
      expect(calls()).toContainEqual(["POST", `${BASE}/plugin-reflect`, { force_discard_backup: true }]),
    );
    expect(attempts).toBe(2);
  });

  it("OPB-REQ-F0819: 「今回は反映しない」では再要求せず、予約を残す", async () => {
    routes.push((method, url) =>
      method === "POST" && url === `${BASE}/plugin-reflect`
        ? {
            status: 409,
            body: { error: "backup_exists", backup: { display_name: "old", host_id: "h", created_at: "2026-12-08T03:21:00Z" } },
          }
        : undefined,
    );
    renderManager();
    await fireEvent.click(within(await openConfirm()).getByRole("button", { name: "実行" }));
    const residual = await screen.findByRole("dialog", { name: /前回のバックアップが残っています/ });
    await fireEvent.click(within(residual).getByRole("button", { name: "今回は反映しない" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls().filter(([m, u]) => m === "POST" && u === `${BASE}/plugin-reflect`)).toHaveLength(1);
    expect(screen.getAllByTestId("reservation")).toHaveLength(1);
  });

  it.each([
    [400, { error: "preflight_failed", message: "対象ホストのDockerデーモンに接続できません" }, "対象ホストのDockerデーモンに接続できません"],
    [409, { error: "job_running" }, "他の処理（新規作成またはプラグインの反映）が実行中です"],
    [409, { error: "operation_in_progress" }, "このインスタンスで他の操作を実行中です"],
  ])("OPB-REQ-F0813, F0815 異常系: 開始できない場合（%s）は理由を表示し、予約を残す", async (status, body, text) => {
    routes.push((method, url) =>
      method === "POST" && url === `${BASE}/plugin-reflect` ? { status, body } : undefined,
    );
    renderManager();
    await fireEvent.click(within(await openConfirm()).getByRole("button", { name: "実行" }));

    expect(await screen.findByTestId("reflect-error")).toHaveTextContent(text);
    expect(screen.getAllByTestId("reservation")).toHaveLength(1);
  });
});

describe("PluginManager: 反映ジョブの表示", () => {
  const runningJob = {
    status: "running",
    target_id: "primary",
    display_name: "本番Redmine",
    host_id: "redmine-host-1",
    reservations: [{ kind: "delete", name: "bar", url: null, ref: null }],
    steps: [{ name: "docker compose build", state: "in_progress", rollback: false }],
    was_running: true,
    restored: false,
    started_at: new Date().toISOString(),
  };

  it("OPB-REQ-F0812: 表示中のインスタンスの反映ジョブがあれば、予約区画の代わりに進捗を表示する", async () => {
    operations.set({ plugin_reflect: runningJob } as never);
    renderManager();
    expect(await screen.findByRole("heading", { name: "プラグインを反映中" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "反映" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0812: 他のインスタンスの反映ジョブは表示しない", async () => {
    operations.set({ plugin_reflect: { ...runningJob, target_id: "other" } } as never);
    renderManager();
    expect(await screen.findByRole("button", { name: "反映" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "プラグインを反映中" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0814: 「反映中止」でPOST /api/plugin-reflect/cancelを呼ぶ", async () => {
    operations.set({ plugin_reflect: runningJob } as never);
    renderManager();
    await fireEvent.click(await screen.findByRole("button", { name: "反映中止" }));
    await waitFor(() => expect(calls()).toContainEqual(["POST", "/opbase/api/plugin-reflect/cancel", undefined]));
  });

  it("OPB-REQ-F0812: 成功の「OK」で確認をbackendへ伝え、onReflectFinishedを呼び予約を取り直す", async () => {
    const onReflectFinished = vi.fn();
    operations.set({
      plugin_reflect: { ...runningJob, status: "succeeded", steps: [{ name: "check", state: "done", rollback: false }] },
    } as never);
    renderManager({ onReflectFinished });
    await fireEvent.click(await screen.findByRole("button", { name: "OK" }));

    await waitFor(() =>
      expect(calls()).toContainEqual(["POST", "/opbase/api/plugin-reflect/acknowledge", undefined]),
    );
    await waitFor(() => expect(onReflectFinished).toHaveBeenCalledOnce());
    expect(calls().filter(([m, u]) => m === "GET" && u === `${BASE}/plugin-reservations`).length).toBeGreaterThanOrEqual(2);
  });

  it("OPB-REQ-F0817: 失敗の「閉じる」で確認をbackendへ伝える", async () => {
    operations.set({
      plugin_reflect: { ...runningJob, status: "failed", message: "x", steps: [{ name: "check", state: "failed", rollback: false }] },
    } as never);
    renderManager();
    await fireEvent.click(await screen.findByRole("button", { name: "閉じる" }));
    await waitFor(() =>
      expect(calls()).toContainEqual(["POST", "/opbase/api/plugin-reflect/acknowledge", undefined]),
    );
  });
});
