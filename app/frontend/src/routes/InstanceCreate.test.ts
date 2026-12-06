// InstanceCreate の単体テスト
// 対応要件: OPB-REQ-F0704, F0705
//
// InstanceCreate.svelte（新設。20-DESIGN-INTERNAL.md「内部設計（追加6）」
// #### routes/InstanceCreate.svelte」参照）の想定する仕様（STEP4実装の仕様）:
//   - `stores/backgroundOperations`の`provisioning`ストアを購読する
//   - `$provisioning.status === "idle"`（またはジョブ未取得）のとき`InstanceCreateForm`を
//     表示する
//   - それ以外（running/succeeded/failed/cancelled）のとき`InstanceCreateProgress`を表示する
//     （進捗・完了・失敗の詳細な出し分けはInstanceCreateProgress自身の責務）
//   - 各状態で表示される操作ボタン（「作成開始」/「作成中止」/「OK」/「維持して終了」/
//     「破棄して終了」、18-DESIGN-provisioning-failure-recovery.md参照。旧「クリア」は廃止）
//     は排他的である（同時に複数表示されない）
//   - `provisioning`ストアはモジュールレベルであり、InstanceCreate.svelteの
//     マウント/アンマウントとは独立して状態を保持し続ける（画面遷移で失われない）ため、
//     一度unmountして再度renderしても、ストアが保持している進捗状態がそのまま表示される

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { get } from "svelte/store";
import { currentView } from "../stores/currentView";

vi.mock("../stores/session", () => ({
  basePath: () => "/opbase",
}));

// vi.mock()のfactoryはファイル先頭（他のimportより前）へホイストされるため、
// 参照するstoreはvi.hoisted()で、かつsvelte/storeのwritable importにも頼らず
// 生成する必要がある（SideMenu.test.tsと同じ理由・同じ手組み実装。2026-08-30判明:
// InstanceCreate.svelte実装前はこのモジュールが実際にimportされていなかったため
// TDZ違反が顕在化していなかった）。
const { mockProvisioning, setMockProvisioning } = vi.hoisted(() => {
  let value: Record<string, unknown> = { status: "idle" };
  let listeners: Array<(v: Record<string, unknown>) => void> = [];
  const store = {
    subscribe(fn: (v: Record<string, unknown>) => void) {
      fn(value);
      listeners.push(fn);
      return () => {
        listeners = listeners.filter((l) => l !== fn);
      };
    },
  };
  const setMockProvisioning = (v: Record<string, unknown>) => {
    value = v;
    listeners.forEach((fn) => fn(value));
  };
  return { mockProvisioning: store, setMockProvisioning };
});

vi.mock("../stores/backgroundOperations", () => ({
  provisioning: mockProvisioning,
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
  start: vi.fn(),
  cancel: vi.fn(),
  discard: vi.fn(),
  keep: vi.fn(),
  // 2026-08-30追加: モックの記載漏れ（backgroundOperations.test.tsの冒頭コメントで
  // 公開APIとして明記されているにもかかわらず、このファイルのモックには含まれていな
  // かった）。InstanceCreateProgress.svelteのonAcknowledge propへ実際に配線される。
  acknowledgeCompletion: vi.fn(),
}));

import InstanceCreate from "./InstanceCreate.svelte";
import { acknowledgeCompletion, discard, keep } from "../stores/backgroundOperations";

describe("InstanceCreate", () => {
  beforeEach(() => {
    setMockProvisioning({ status: "idle" });
    currentView.set("instanceCreate");
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ groups: [] }) }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("OPB-REQ-F0705: status=idleの場合「作成開始」ボタンのみが表示される" +
    "（作成中止・OK・維持して終了・破棄して終了は表示されない）", async () => {
    render(InstanceCreate);

    await waitFor(() => expect(fetch).toHaveBeenCalled());

    expect(screen.getByRole("button", { name: "作成開始" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成中止" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "維持して終了" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "破棄して終了" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0705: status=runningの場合「作成中止」ボタンのみが表示される", () => {
    setMockProvisioning({
      status: "running",
      steps: [{ name: "init", state: "in_progress" }],
      message: null,
    });
    render(InstanceCreate);

    expect(screen.getByRole("button", { name: "作成中止" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成開始" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "維持して終了" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "破棄して終了" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0705: status=succeededの場合「OK」ボタンのみが表示される", () => {
    setMockProvisioning({
      status: "succeeded",
      steps: [],
      message: null,
      result: {
        display_name: "新規Redmine",
        host_id: "host-a",
        product: "redmine",
        version: "6.1.4",
        url: "http://host-a.example.com/redmine-foo",
      },
    });
    render(InstanceCreate);

    expect(screen.getByRole("button", { name: "OK" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成開始" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成中止" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "維持して終了" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "破棄して終了" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0704, 2026-09-01追加: 「OK」押下でacknowledgeCompletion()に加えて" +
    "Home画面へ遷移する（currentViewを'home'にする）", async () => {
    setMockProvisioning({
      status: "succeeded",
      steps: [],
      message: null,
      result: {
        display_name: "新規Redmine",
        host_id: "host-a",
        product: "redmine",
        version: "6.1.4",
        url: "http://host-a.example.com/redmine-foo",
      },
    });
    render(InstanceCreate);

    await fireEvent.click(screen.getByRole("button", { name: "OK" }));

    expect(acknowledgeCompletion).toHaveBeenCalledOnce();
    expect(get(currentView)).toBe("home");
  });

  it("OPB-REQ-F0705, F0706, F0711: status=failedの場合「維持して終了」「破棄して終了」" +
    "ボタンが表示される", () => {
    setMockProvisioning({
      status: "failed",
      steps: [{ name: "migrate", state: "failed" }],
      message: "migrate に失敗しました",
    });
    render(InstanceCreate);

    expect(screen.getByRole("button", { name: "維持して終了" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "破棄して終了" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成開始" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "作成中止" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0711, 18-DESIGN-provisioning-failure-recovery.md: 「維持して終了」押下で" +
    "backgroundOperationsのkeep()が呼ばれる", async () => {
    setMockProvisioning({
      status: "failed",
      steps: [{ name: "migrate", state: "failed" }],
      message: "migrate に失敗しました",
    });
    render(InstanceCreate);

    await fireEvent.click(screen.getByRole("button", { name: "維持して終了" }));

    expect(keep).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0706, 18-DESIGN-provisioning-failure-recovery.md: 「破棄して終了」を" +
    "確認ダイアログの「実行」まで進めるとbackgroundOperationsのdiscard()が呼ばれる", async () => {
    setMockProvisioning({
      status: "failed",
      steps: [{ name: "migrate", state: "failed" }],
      message: "migrate に失敗しました",
      display_name: "新規Redmine",
    });
    render(InstanceCreate);

    await fireEvent.click(screen.getByRole("button", { name: "破棄して終了" }));
    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    expect(discard).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0704: 「実行中」に他画面へ遷移（unmount）し「新規作成」へ戻っても" +
    "（再render）、進捗状態が保持されている（ストアを介した検証）", () => {
    setMockProvisioning({
      status: "running",
      steps: [{ name: "generate", state: "in_progress" }],
      message: null,
    });
    const { unmount } = render(InstanceCreate);
    expect(screen.getByRole("button", { name: "作成中止" })).toBeInTheDocument();

    unmount();
    // ストア自体はモジュールレベルのため、unmountしても値は変化しない
    render(InstanceCreate);

    expect(screen.getByRole("button", { name: "作成中止" })).toBeInTheDocument();
  });
});
