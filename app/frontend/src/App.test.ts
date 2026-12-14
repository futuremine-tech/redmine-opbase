// App の単体テスト（新設）
// 対応要件: OPB-REQ-F0401, OPB-REQ-F0402, OPB-REQ-F0404
//
// App.svelte（既存実装）の画面分岐を検証する:
//   - sessionChecked完了まで「読み込み中...」を表示する
//   - currentUserがnullの場合、Login（ログイン画面）を表示する（F0401）
//   - currentUserが設定されている場合、Header+SideMenu+Home（左サイドメニュー構造）を
//     表示し、Loginは表示しない（F0402）
//   - ログアウト操作（currentUserがnullへ戻る）を経ると、再びLogin画面へ戻る（F0404境界値）
//
// restoreSession()はGET /api/auth/meを呼ぶため、実fetchを発生させないようモックする
// （currentUserストア自体は実物を使い、テストから直接set()して状態を切り替える）。
// SideMenu・InstanceList・EventPanelが依存するstores/targets・stores/eventsと、
// App.svelte自身が依存するstores/backgroundOperationsも同様の理由でモックする
// （Home.test.tsのモック方針に倣う）。

import { render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./stores/session", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./stores/session")>();
  return {
    ...actual,
    restoreSession: vi.fn().mockResolvedValue(undefined),
  };
});

vi.mock("./stores/backgroundOperations", () => ({
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
  // InstanceDetail・PluginManagerが参照する（プラグインの反映、1G-DESIGN-plugin-management.md 8節）
  pluginReflect: { subscribe: (fn: (v: unknown) => void) => { fn({ status: "idle" }); return () => {}; } },
  cancelPluginReflect: vi.fn(),
  acknowledgePluginReflect: vi.fn(),
  fetchOperations: vi.fn(),
}));

vi.mock("./stores/targets", () => ({
  targets: { subscribe: (fn: (v: unknown[]) => void) => { fn([]); return () => {}; } },
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

vi.mock("./stores/events", () => ({
  events: { subscribe: (fn: (v: unknown[]) => void) => { fn([]); return () => {}; } },
  fetchEvents: vi.fn(),
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

import App from "./App.svelte";
import { currentUser, notifySessionExpired } from "./stores/session";
import { startPolling, stopPolling } from "./stores/backgroundOperations";
import { currentView } from "./stores/currentView";
import { selectedTarget } from "./stores/selectedTarget";

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  currentUser.set(null);
  currentView.set("home");
  selectedTarget.set(null);
  vi.unstubAllGlobals();
});

describe("App", () => {
  it("OPB-REQ-F0401: 未ログイン時にログイン画面（ユーザー名入力欄）を表示する", async () => {
    currentUser.set(null);
    render(App);

    expect(await screen.findByLabelText("ユーザー名")).toBeInTheDocument();
  });

  it("OPB-REQ-F0402: ログイン後は左サイドメニュー構造の画面へ切り替わり、ログイン画面は表示しない", async () => {
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    render(App);

    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    expect(screen.queryByLabelText("ユーザー名")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0404境界値: ログアウト操作（currentUserがnullへ戻る）後はログイン画面へ戻る", async () => {
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    render(App);
    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });

    currentUser.set(null);

    expect(await screen.findByLabelText("ユーザー名")).toBeInTheDocument();
  });

  // OPB #153: 作成状況の定期確認（stores/backgroundOperationsのstartPolling/stopPolling）は
  // ログイン状態（currentUser）に連動して開始・停止する（15-DESIGN-instance-provisioning.md）。
  it("OPB-REQ-F0704（#153）: ログイン画面からログインする（currentUserが設定される）と" +
    "作成状況の定期確認が開始される", async () => {
    currentUser.set(null);
    render(App);
    expect(await screen.findByLabelText("ユーザー名")).toBeInTheDocument();
    expect(startPolling).not.toHaveBeenCalled();

    // login()成功時と同じくcurrentUserを設定する
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });

    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    expect(startPolling).toHaveBeenCalledTimes(1);
  });

  it("OPB-REQ-F0704（#153）: セッションを復元できた（ログイン状態で表示した）場合、" +
    "作成状況の定期確認が1回だけ開始される", async () => {
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    render(App);

    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    expect(startPolling).toHaveBeenCalledTimes(1);
  });

  it("OPB-REQ-F0704（#153）: ログアウトする（currentUserがnullへ戻る）と" +
    "作成状況の定期確認が停止される", async () => {
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    render(App);
    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    vi.mocked(stopPolling).mockClear();

    currentUser.set(null);

    expect(await screen.findByLabelText("ユーザー名")).toBeInTheDocument();
    expect(stopPolling).toHaveBeenCalled();
  });

  it("OPB-REQ-F0409（#153）: セッション切断を検知する（notifySessionExpired）と、" +
    "ログイン画面へ戻り、作成状況の定期確認が停止される（401の再送が続かない）", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    render(App);
    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    vi.mocked(stopPolling).mockClear();

    notifySessionExpired();

    expect(await screen.findByLabelText("ユーザー名")).toBeInTheDocument();
    expect(stopPolling).toHaveBeenCalled();
  });

  it("OPB-REQ-F0504: currentView=\"instanceDetail\"のときHeader・SideMenuを維持したまま" +
    "<main>がInstanceDetailへ切り替わる", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({
          id: "primary",
          display_name: "本番Redmine",
          host_id: "redmine-host-1",
          workspace_path: "/opt/redmine-workspaces/primary",
          product: "redmine",
          redmine_version: "6.0.3",
          ruby_version: null,
          plugins: null,
          redmine_container: null,
          db_container: null,
          db_connection: null,
          disk_usage: null,
          publish_status: null,
          publish_url: null,
          detail_error: null,
        }),
      }),
    );
    currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });
    selectedTarget.set("primary");
    currentView.set("instanceDetail");
    render(App);

    // Header・SideMenuは維持される（instanceCreateと同じ既存構造）
    await waitFor(() => {
      expect(screen.getByText("Home")).toBeInTheDocument();
    });
    expect(await screen.findByTestId("back-to-list")).toBeInTheDocument();
  });
});
