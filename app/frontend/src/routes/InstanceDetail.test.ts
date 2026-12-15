// InstanceDetail の単体テスト
// 対応要件: OPB-REQ-F0504, F0801〜F0804
//
// InstanceDetail.svelte（1E-DESIGN-instance-detail-display.md参照）の想定する仕様
// （STEP4実装の仕様）:
//   - `export let targetId: string;`
//   - マウント時に`GET /api/targets/{targetId}`をfetchする（credentials: "include"）
//   - レスポンスの`detail_error`が非nullの場合、画面全体を失敗表示
//     （`data-testid="detail-error"`）とし、「詳細を見る」トグル（押下で`detail_error`の
//     内容を`<pre>`展開）のみを表示する。左右カラムの個別情報は表示しない
//   - `detail_error`がnullの場合、2カラムで表示する:
//     左: ワークスペース詳細（ホスト・ワークスペースパス・製品・バージョン・Rubyバージョン・
//         ディスク使用量）＋導入済みプラグイン一覧
//     右: コンテナ状態（redmine/db、名称＋状態バッジ。`db_container`がnullの場合
//         「取得できません」）＋DB接続情報（nullの場合「取得できません」）＋公開設定状態
//   - コンテナ状態バッジは`data-testid="container-state"`、正常/異常/不明の3値
//     （running→正常/green-400, stopped→異常/red-400, unknown→不明/gray-400。
//     OPB-REQ-F0802の確定要件文言どおり「停止」ではなく「異常」とする点がInstanceListの
//     一覧表示（正常/停止/不明）と異なる）
//   - プラグインは`source`が非nullならリンク化、nullなら「[手動配置]」と表示する
//   - 公開設定状態は`data-testid="publish-status"`。`publish_status==="normal"`のときのみ
//     `publish_url`をリンクで表示する
//   - 「← 一覧へ戻る」リンク（`data-testid="back-to-list"`）押下で`currentView`ストアを
//     "home"へ設定する
//
// 操作機能（1F-DESIGN-instance-operations.md、OPB-REQ-F0805〜F0809、STEP4実装の仕様）:
//   - 「起動」（`data-testid="start-button"`）「停止」（`data-testid="stop-button"`）は
//     トグル表示（排他、同時には表示されない。実機確認でのフィードバックにより、常時両方
//     表示から変更）。redmine/dbコンテナのいずれかが`"running"`なら「停止」、それ以外
//     （両方`"stopped"`・`"unknown"`・取得できません含む）は「起動」を表示する。見た目は
//     同じ色（青、`bg-blue-600`。破壊的操作ではないため停止のみ赤にしない）とし、カード
//     （`bg-gray-800`）の外に配置する。「公開設定を再試行」（`data-testid="publish-retry-button"`）は
//     `publish_status === "abnormal"`の場合のみ表示する
//   - いずれかのボタン押下で`ConfirmDialog`（`role="dialog"`、確認メッセージを`message`
//     として渡す）を表示し、「実行」クリックで確認後に該当のPOSTエンドポイント
//     （`/api/targets/{id}/start`|`/stop`|`/publish-retry`）を呼ぶ
//   - POST応答を待つ間は`data-testid="operation-spinner"`（回転スピナー、経過秒数の
//     カウントアップ表示はしない）を表示し、起動・停止・再試行ボタンをすべて無効化する
//   - 応答後、`data-testid="operation-result"`に結果メッセージを表示する（成功時green-400、
//     失敗時red-400）。失敗時かつ`detail`が非nullの場合のみ
//     `data-testid="operation-detail-toggle"`（「詳細を見る」/「詳細を閉じる」）で
//     `data-testid="operation-detail"`（`<pre>`展開）を表示できる
//   - いずれかの操作が成功（`ok: true`）した場合、結果表示後に`GET /api/targets/{id}`を
//     再実行して画面を更新する（公開設定の再試行成功時も、publish_statusの表示更新・
//     再試行ボタンの非表示化のために再取得が必要）

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { get } from "svelte/store";

vi.mock("../stores/session", () => ({
  basePath: () => "/opbase",
  notifySessionExpired: vi.fn(),
}));

import InstanceDetail from "./InstanceDetail.svelte";
import { currentView } from "../stores/currentView";
import * as session from "../stores/session";

const fullDetail = {
  id: "primary",
  display_name: "本番Redmine",
  host_id: "redmine-host-1",
  workspace_path: "/opt/redmine-workspaces/primary",
  product: "redmine",
  redmine_version: "6.0.3",
  ruby_version: "4.0.10",
  plugins: [
    { name: "redmineup_tags", source: "https://example.com/redmineup_tags.git", ref: "v2.1.0" },
    { name: "manually_placed_plugin", source: null, ref: null },
  ],
  redmine_container: { name: "primary-redmine-1", state: "running" },
  db_container: { name: "primary-db-1", state: "stopped" },
  db_connection: { host: "db", port: 5432, published_port: 55432 },
  disk_usage: {
    workspace_bytes: 1_200_000_000,
    db_volume_bytes: 340_000_000,
    disk_total_bytes: 50_000_000_000,
    disk_used_bytes: 12_400_000_000,
    disk_avail_bytes: 37_600_000_000,
  },
  publish_status: "normal",
  publish_url: "https://primary.example.com/primary",
  detail_error: null,
};

function stubFetch(body: unknown, ok = true) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok, status: ok ? 200 : 401, json: async () => body })),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  currentView.set("home");
});

describe("InstanceDetail", () => {
  it("OPB-REQ-F0504: マウント時にGET /api/targets/{targetId}をfetchする", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await waitFor(() => expect(fetch).toHaveBeenCalled());
    const [url, options] = vi.mocked(fetch).mock.calls[0];
    expect(String(url)).toBe("/opbase/api/targets/primary");
    expect(options).toMatchObject({ credentials: "include" });
  });

  it("OPB-REQ-F0801: ワークスペース詳細（ホスト・パス・製品・バージョン・Rubyバージョン）を表示する", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByText("redmine-host-1")).toBeInTheDocument();
    expect(screen.getByText("/opt/redmine-workspaces/primary")).toBeInTheDocument();
    expect(screen.getByText("Redmine")).toBeInTheDocument();
    expect(screen.getByText("6.0.3")).toBeInTheDocument();
    expect(screen.getByText("4.0.10")).toBeInTheDocument();
  });

  it("OPB-REQ-F0801: 導入済みプラグインを表示し、sourceがあればリンク、無ければ[手動配置]とする", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    const link = await screen.findByRole("link", {
      name: "https://example.com/redmineup_tags.git",
    });
    expect(link).toHaveAttribute("href", "https://example.com/redmineup_tags.git");
    expect(screen.getByText("[手動配置]")).toBeInTheDocument();
  });

  it("OPB-REQ-F0801境界値: pluginsが空配列の場合「導入済みプラグインはありません」と表示する", async () => {
    stubFetch({ ...fullDetail, plugins: [] });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByText("導入済みプラグインはありません")).toBeInTheDocument();
  });

  it("OPB-REQ-F0802: redmine/dbコンテナの状態を正常/異常/不明の3値で表示する", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    const badges = await screen.findAllByTestId("container-state");
    expect(badges).toHaveLength(2);
    expect(badges[0]).toHaveTextContent("正常");
    expect(badges[0]).toHaveAttribute("data-state", "normal");
    expect(badges[1]).toHaveTextContent("異常");
    expect(badges[1]).toHaveAttribute("data-state", "abnormal");
  });

  it("OPB-REQ-F0802: DB接続情報（host/port、published_portがあれば併記）を表示する", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByText(/db:5432/)).toBeInTheDocument();
    expect(screen.getByText(/55432/)).toBeInTheDocument();
  });

  it("OPB-REQ-F0802: db_containerがnullの場合「取得できません」と表示する", async () => {
    stubFetch({ ...fullDetail, db_container: null, db_connection: null });
    render(InstanceDetail, { targetId: "primary" });

    const messages = await screen.findAllByText("取得できません");
    expect(messages.length).toBeGreaterThanOrEqual(2);
  });

  it("OPB-REQ-F0801: ruby_version・pluginsがnull（RDC未対応）の場合、個別に「取得できません」と表示する", async () => {
    stubFetch({ ...fullDetail, ruby_version: null, plugins: null });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findAllByText("取得できません")).not.toHaveLength(0);
  });

  it("OPB-REQ-F0803: publish_status=normalのときpublish_urlをリンクで表示する", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    const link = await screen.findByRole("link", {
      name: "https://primary.example.com/primary",
    });
    expect(link).toHaveAttribute("href", "https://primary.example.com/primary");
  });

  it("OPB-REQ-F0803: publish_statusがnormal以外のときはURLを表示しない", async () => {
    stubFetch({ ...fullDetail, publish_status: "unconfigured", publish_url: null });
    render(InstanceDetail, { targetId: "primary" });

    await screen.findByTestId("publish-status");
    expect(
      screen.queryByRole("link", { name: "https://primary.example.com/primary" })
    ).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0804: detail_errorが非nullの場合、画面全体を失敗表示し「詳細を見る」で展開できる", async () => {
    stubFetch({ ...fullDetail, detail_error: "not_connected" });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("detail-error")).toBeInTheDocument();
    expect(screen.queryByTestId("container-state")).not.toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "詳細を見る" }));
    expect(screen.getByText("not_connected")).toBeInTheDocument();
  });

  it("「← 一覧へ戻る」押下でcurrentViewが\"home\"になる", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await screen.findByTestId("back-to-list");
    currentView.set("instanceDetail");
    await fireEvent.click(screen.getByTestId("back-to-list"));

    expect(get(currentView)).toBe("home");
  });

  it("OPB-REQ-F0409: 401応答時はnotifySessionExpiredを呼ぶ", async () => {
    stubFetch({ error: "unauthenticated" }, false);
    render(InstanceDetail, { targetId: "primary" });

    await waitFor(() => expect(session.notifySessionExpired).toHaveBeenCalled());
  });

  it("OPB-REQ-F0805: redmine/dbいずれかがrunningの場合「停止」ボタンを表示する（トグル表示）", async () => {
    stubFetch(fullDetail); // redmine_container.state === "running"
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("stop-button")).toBeInTheDocument();
    expect(screen.queryByTestId("start-button")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0805: redmine/db両方がstoppedの場合「起動」ボタンを表示する（トグル表示）", async () => {
    stubFetch({
      ...fullDetail,
      redmine_container: { name: "primary-redmine-1", state: "stopped" },
      db_container: { name: "primary-db-1", state: "stopped" },
    });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("start-button")).toBeInTheDocument();
    expect(screen.queryByTestId("stop-button")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0806: publish_statusがabnormalの場合のみ「公開設定を再試行」ボタンが表示される", async () => {
    stubFetch({ ...fullDetail, publish_status: "abnormal" });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("publish-retry-button")).toBeInTheDocument();
  });

  it("OPB-REQ-F0806: publish_statusがnormalの場合「公開設定を再試行」ボタンは表示されない", async () => {
    stubFetch(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await screen.findByTestId("stop-button");
    expect(screen.queryByTestId("publish-retry-button")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0805, F0809: 停止ボタン押下で確認ダイアログが表示され、確認するとPOSTを呼ぶ", async () => {
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ ok: true, message: "停止しました", detail: null }) };
      }
      return { ok: true, status: 200, json: async () => fullDetail };
    });
    vi.stubGlobal("fetch", fetchMock);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByTestId("stop-button"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("インスタンスを停止しますか？")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/opbase/api/targets/primary/stop",
        expect.objectContaining({ method: "POST", credentials: "include" }),
      ),
    );
  });

  it("OPB-REQ-F0809: 操作中は回転スピナーを表示し、ボタンを無効化する", async () => {
    let resolvePost: (value: unknown) => void = () => {};
    const postPromise = new Promise((resolve) => {
      resolvePost = resolve;
    });
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.method === "POST") {
        await postPromise;
        return { ok: true, status: 200, json: async () => ({ ok: true, message: "停止しました", detail: null }) };
      }
      return { ok: true, status: 200, json: async () => fullDetail };
    });
    vi.stubGlobal("fetch", fetchMock);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByTestId("stop-button"));
    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    expect(await screen.findByTestId("operation-spinner")).toBeInTheDocument();
    expect(screen.getByTestId("stop-button")).toBeDisabled();

    resolvePost(undefined);
    await waitFor(() => expect(screen.queryByTestId("operation-spinner")).not.toBeInTheDocument());
  });

  it("OPB-REQ-F0805: 操作成功後、結果表示に続けて詳細を再取得する", async () => {
    let getCallCount = 0;
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.method === "POST") {
        return { ok: true, status: 200, json: async () => ({ ok: true, message: "停止しました", detail: null }) };
      }
      // 詳細（GET /api/targets/{id}）の取得だけを数える（予約件数の取得は含めない）
      if (String(url) === "/opbase/api/targets/primary") getCallCount += 1;
      return { ok: true, status: 200, json: async () => fullDetail };
    });
    vi.stubGlobal("fetch", fetchMock);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByTestId("stop-button"));
    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    await waitFor(() => expect(screen.getByTestId("operation-result")).toHaveTextContent("停止しました"));
    await waitFor(() => expect(getCallCount).toBe(2));
  });

  it("OPB-REQ-F0808: 操作が失敗した場合、失敗メッセージと「詳細を見る」で技術的な出力を表示する", async () => {
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.method === "POST") {
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: false, message: "停止に失敗しました", detail: "docker compose stop failed: timeout" }),
        };
      }
      return { ok: true, status: 200, json: async () => fullDetail };
    });
    vi.stubGlobal("fetch", fetchMock);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByTestId("stop-button"));
    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    expect(await screen.findByTestId("operation-result")).toHaveTextContent("停止に失敗しました");
    expect(screen.queryByTestId("operation-detail")).not.toBeInTheDocument();

    await fireEvent.click(screen.getByTestId("operation-detail-toggle"));
    expect(screen.getByTestId("operation-detail")).toHaveTextContent("docker compose stop failed: timeout");
  });
});

// プラグイン管理（1G-DESIGN-plugin-management.md 2.1節・6.4節・8節、STEP4実装の仕様）:
//   - 見出しの下にタブ（role="tab"）「概要」「プラグイン管理」。既定は概要。各タブの中身は
//     role="tabpanel"（タブ名でラベル付け）。プラグイン管理タブではPluginManagerを表示する
//   - マウント時に GET /api/targets/{id}/plugin-reservations も取得し、予約があれば
//     プラグイン管理タブに「予約 N件」のバッジ、表示中のインスタンスの反映ジョブが実行中なら
//     「反映中」のバッジを付ける
//   - 概要タブの導入済みプラグイン欄に「プラグイン管理へ →」を置き、押すとタブを切り替える
//   - 表示中のインスタンスの反映ジョブが実行中（pluginReflect.status==="running"かつtarget_id一致）
//     の間は、起動・停止ボタンを無効化し「プラグインの反映中のため、起動・停止はできません」と表示する
//   - 導入済みプラグインのsourceは`https://`で始まる場合だけリンクにする（`javascript:`等をリンクにしない）
describe("InstanceDetail: プラグイン管理", () => {
  function stubRoutes(detailBody: unknown, reservationsBody: unknown = { reservations: [] }) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        const url = String(input);
        const body = url.endsWith("/plugin-reservations") ? reservationsBody : detailBody;
        return { ok: true, status: 200, json: async () => body };
      }),
    );
  }

  afterEach(async () => {
    const { operations } = await import("../stores/backgroundOperations");
    operations.set({});
  });

  async function setReflect(job: Record<string, unknown>) {
    const { operations } = await import("../stores/backgroundOperations");
    operations.set({ plugin_reflect: job } as never);
  }

  it("OPB-REQ-F0810: 概要・プラグイン管理のタブを持ち、既定は概要", async () => {
    stubRoutes(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    const overviewTab = await screen.findByRole("tab", { name: /概要/ });
    const pluginTab = screen.getByRole("tab", { name: /プラグイン管理/ });
    expect(overviewTab).toHaveAttribute("aria-selected", "true");
    expect(pluginTab).toHaveAttribute("aria-selected", "false");
    expect(await screen.findByTestId("stop-button")).toBeInTheDocument();
  });

  it("OPB-REQ-F0810: プラグイン管理タブへ切り替えると、概要の内容を隠してプラグイン管理を表示する", async () => {
    stubRoutes(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByRole("tab", { name: /プラグイン管理/ }));

    expect(screen.getByRole("tab", { name: /プラグイン管理/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel", { name: /プラグイン管理/ })).toBeInTheDocument();
    expect(screen.queryByTestId("stop-button")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0810: 概要の「プラグイン管理へ →」でタブを切り替える", async () => {
    stubRoutes(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await fireEvent.click(await screen.findByRole("button", { name: "プラグイン管理へ →" }));

    expect(screen.getByRole("tab", { name: /プラグイン管理/ })).toHaveAttribute("aria-selected", "true");
  });

  it("OPB-REQ-F0810: 予約があればプラグイン管理タブに「予約 N件」のバッジを付ける", async () => {
    stubRoutes(fullDetail, {
      reservations: [
        { kind: "delete", name: "redmineup_tags", url: null, ref: null },
        { kind: "add", name: "foo", url: "https://example.com/foo.git", ref: null },
      ],
    });
    render(InstanceDetail, { targetId: "primary" });

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: /プラグイン管理/ })).toHaveTextContent("予約 2件"),
    );
    expect(vi.mocked(fetch).mock.calls.map(([u]) => String(u))).toContain(
      "/opbase/api/targets/primary/plugin-reservations",
    );
  });

  it("OPB-REQ-F0811境界値: Redmineが停止しDBだけが動いている場合、反映の確認ダイアログは停止中として案内する", async () => {
    stubRoutes(
      {
        ...fullDetail,
        redmine_container: { name: "primary-redmine-1", state: "stopped" },
        db_container: { name: "primary-db-1", state: "running" },
      },
      { reservations: [{ kind: "delete", name: "redmineup_tags", url: null, ref: null }] },
    );
    render(InstanceDetail, { targetId: "primary" });
    await fireEvent.click(await screen.findByRole("tab", { name: /プラグイン管理/ }));
    await screen.findAllByTestId("reservation");
    await fireEvent.click(screen.getByRole("button", { name: "反映" }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("このインスタンスは停止中です。反映が成功しても停止したままです。");
  });

  it("OPB-REQ-F0811: Redmineが動いていれば、反映の確認ダイアログは稼働中として案内する", async () => {
    stubRoutes(fullDetail, {
      reservations: [{ kind: "delete", name: "redmineup_tags", url: null, ref: null }],
    });
    render(InstanceDetail, { targetId: "primary" });
    await fireEvent.click(await screen.findByRole("tab", { name: /プラグイン管理/ }));
    await screen.findAllByTestId("reservation");
    await fireEvent.click(screen.getByRole("button", { name: "反映" }));

    expect(screen.getByRole("dialog")).toHaveTextContent("このインスタンスは稼働中です");
  });

  it("OPB-REQ-F0812: 表示中のインスタンスの反映が実行中ならタブに「反映中」のバッジを付ける", async () => {
    await setReflect({ status: "running", target_id: "primary", steps: [] });
    stubRoutes(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: /プラグイン管理/ })).toHaveTextContent("反映中"),
    );
  });

  it("OPB-REQ-F0813: 反映の実行中は起動・停止ボタンを無効化し、理由を表示する", async () => {
    await setReflect({ status: "running", target_id: "primary", steps: [] });
    stubRoutes(fullDetail);
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("stop-button")).toBeDisabled();
    expect(screen.getByText("プラグインの反映中のため、起動・停止はできません")).toBeInTheDocument();
  });

  it("OPB-REQ-F0813: 停止中に見えても、反映の実行中は「起動」を押せない", async () => {
    await setReflect({ status: "running", target_id: "primary", steps: [] });
    stubRoutes({
      ...fullDetail,
      redmine_container: { name: "primary-redmine-1", state: "stopped" },
      db_container: { name: "primary-db-1", state: "stopped" },
    });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByTestId("start-button")).toBeDisabled();
  });

  it("OPB-REQ-F0813: 他のインスタンスの反映中や、反映の終了後は起動・停止できる", async () => {
    await setReflect({ status: "running", target_id: "other", steps: [] });
    stubRoutes(fullDetail);
    const { unmount } = render(InstanceDetail, { targetId: "primary" });
    expect(await screen.findByTestId("stop-button")).toBeEnabled();
    unmount();

    await setReflect({ status: "failed", target_id: "primary", steps: [] });
    render(InstanceDetail, { targetId: "primary" });
    expect(await screen.findByTestId("stop-button")).toBeEnabled();
    expect(screen.getByRole("tab", { name: /プラグイン管理/ })).toBeInTheDocument();
  });

  it("OPB-REQ-F0801: sourceがhttps://で始まらない場合はリンクにしない", async () => {
    stubRoutes({
      ...fullDetail,
      plugins: [
        { name: "evil", source: "javascript:alert(1)", ref: null },
        { name: "plain", source: "http://example.com/plain.git", ref: null },
      ],
    });
    render(InstanceDetail, { targetId: "primary" });

    expect(await screen.findByText("javascript:alert(1)")).toBeInTheDocument();
    expect(screen.getByText("http://example.com/plain.git")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "javascript:alert(1)" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "http://example.com/plain.git" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /概要/ })).toBeInTheDocument();
  });
});
