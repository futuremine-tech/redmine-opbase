// InstanceCreateProgress の単体テスト
// 対応要件: OPB-REQ-F0703〜F0708
//
// InstanceCreateProgress.svelte（新設。20-DESIGN-INTERNAL.md「内部設計（追加6）」
// #### lib/components/InstanceCreateProgress.svelte」・15-DESIGN-instance-provisioning.md
// 「進捗表示のステップモデル」参照）の想定する仕様（STEP4実装の仕様）:
//   - props: `provisioning: { status: "running" | "succeeded" | "failed" | "cancelled";
//     steps: { name: string; state: "done" | "in_progress" | "pending" | "failed" }[];
//     message: string | null; result?: { display_name, host_id, product, version, url } }`
//   - status="running"または"failed"/"cancelled"の間は、`steps`を8ステップ
//     （プラグイン含める指定時。含めない場合は7ステップ、`add-plugin`を含まない）の
//     チェックリストとして表示する:
//     - state="done"のステップにはチェックマーク相当（`data-testid="step-done"`）を表示
//     - state="in_progress"のステップには実行中を示す表示（`data-testid="step-in-progress"`）
//     - state="pending"のステップは未着手のまま
//     - state="failed"のステップにはエラー表示（`data-testid="step-failed"`）をし、
//       それより後ろのステップはpendingのまま変化しない
//   - status="succeeded"も含め全状態で同じレイアウト（タイトル・作成条件・ステップ一覧）を
//     使う（2026-09-01変更、design_log参照。「完了」専用の別構成画面は廃止し、進捗確認画面の
//     1状態として統合した。将来のリバースプロキシ設定導線を、完了状態の進捗確認画面から
//     続けて追加しやすくするため。`result`（display_name・host_id・product・version・url）は
//     propの型としては残すが、この画面では描画しない）
//   - status="failed"/"cancelled"の場合、`message`をテキストとして表示し、「維持して終了」
//     「破棄して終了」ボタンを表示する（18-DESIGN-provisioning-failure-recovery.md参照。
//     旧「クリア」ボタン・`onClear`は廃止）。`detail`（技術的な出力）が真値の場合のみ
//     「詳細を見る」ボタンも表示し、クリックで開閉トグルし内容（`<pre>`）を表示する。
//     「維持して終了」押下で即座に`onKeep()`を呼ぶ。「破棄して終了」押下では即座に
//     `onDiscard()`を呼ばず確認ダイアログ（`ConfirmDialog`、表示名を含む警告文）を開き、
//     ダイアログの「実行」押下でのみ`onDiscard()`を呼ぶ
//   - status="running"の場合、「作成中止」ボタンを表示する（押下で`onCancel()`を呼ぶ）
//   - status="succeeded"の場合、「所要時間」（進捗確認画面が成功状態へ切り替わった時点の
//     `started_at`との差分の目安）と「OK」ボタンを表示する（押下で`onAcknowledge()`を呼ぶ）
//   - `onCancel`/`onKeep`/`onDiscard`/`onAcknowledge`はいずれもコールバックprops
//     （2026-08-29修正: 当初`on:cancel`等のカスタムイベント+`component.$on()`で検証する
//     設計だったが、Svelte 5では`component.$on()`が廃止されており動作しないことが
//     `VersionTagCombobox.svelte`の動作確認時に判明したため変更した）

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/svelte";
import type { ComponentProps } from "svelte";
import InstanceCreateProgress from "./InstanceCreateProgress.svelte";

function runningProvisioning(overrides: Record<string, unknown> = {}) {
  return {
    status: "running" as const,
    steps: [
      { name: "init", state: "done" },
      { name: "add-plugin", state: "done" },
      { name: "generate", state: "done" },
      { name: "prepare-db", state: "in_progress" },
      { name: "docker compose build", state: "pending" },
      { name: "migrate", state: "pending" },
      { name: "docker compose up -d", state: "pending" },
      { name: "check", state: "pending" },
    ],
    message: null,
    display_name: "新規Redmine",
    host_id: "host-a",
    product: "redmine",
    base_image: "library/redmine:6.1.4",
    relative_url_root: "/redmine-foo",
    started_at: "2026-09-01T00:00:00.000Z",
    ...overrides,
  };
}

describe("InstanceCreateProgress", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("OPB-REQ-F0704, 2026-09-01追加: status=runningの場合タイトルが「新規インスタンス" +
    "作成中」になる", () => {
    render(InstanceCreateProgress, { provisioning: runningProvisioning() });

    expect(screen.getByRole("heading")).toHaveTextContent("新規インスタンス作成中");
  });

  it("OPB-REQ-F0704, 2026-09-01追加: status=failedの場合タイトルが「作成に失敗しました」" +
    "になる", () => {
    const provisioning = runningProvisioning({
      status: "failed",
      message: "docker compose build に失敗しました",
    });
    render(InstanceCreateProgress, { provisioning });

    expect(screen.getByRole("heading")).toHaveTextContent("作成に失敗しました");
  });

  it("OPB-REQ-F0704, 2026-09-01追加: status=cancelledの場合タイトルが「作成を中止しました」" +
    "になる", () => {
    const provisioning = runningProvisioning({ status: "cancelled", message: null });
    render(InstanceCreateProgress, { provisioning });

    expect(screen.getByRole("heading")).toHaveTextContent("作成を中止しました");
  });

  it("OPB-REQ-F0704, 2026-09-01追加: 確認ダイアログと同じ作成条件（表示名・対象ホスト・" +
    "製品・イメージ・公開パス）が表示される", () => {
    render(InstanceCreateProgress, { provisioning: runningProvisioning() });

    expect(screen.getByText("新規Redmine")).toBeInTheDocument();
    expect(screen.getByText("host-a")).toBeInTheDocument();
    expect(screen.getByText("redmine")).toBeInTheDocument();
    expect(screen.getByText("library/redmine:6.1.4")).toBeInTheDocument();
    expect(screen.getByText("/redmine-foo")).toBeInTheDocument();
  });

  it("OPB-REQ-F0704, 2026-09-01追加: status=runningの場合、started_atからの経過時間が" +
    "1秒ごとに更新表示される（ポーリング間隔とは独立）", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-01T00:00:05.000Z"));

    render(InstanceCreateProgress, {
      provisioning: runningProvisioning({ started_at: "2026-09-01T00:00:00.000Z" }),
    });

    expect(screen.getByText("5秒", { exact: false })).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(3000);

    expect(screen.getByText("8秒", { exact: false })).toBeInTheDocument();
  });

  it("OPB-REQ-F0703: プラグインを含める指定（add-plugin含む）の場合、8ステップの" +
    "チェックリストが表示される", () => {
    render(InstanceCreateProgress, { provisioning: runningProvisioning() });

    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(8);
    expect(screen.getByText("add-plugin")).toBeInTheDocument();
  });

  it("OPB-REQ-F0703: プラグインを含めない指定（add-pluginを含まない）の場合、7ステップの" +
    "チェックリストが表示される", () => {
    const provisioning = runningProvisioning({
      steps: [
        { name: "init", state: "done" },
        { name: "generate", state: "in_progress" },
        { name: "prepare-db", state: "pending" },
        { name: "docker compose build", state: "pending" },
        { name: "migrate", state: "pending" },
        { name: "docker compose up -d", state: "pending" },
        { name: "check", state: "pending" },
      ],
    });
    render(InstanceCreateProgress, { provisioning });

    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(7);
    expect(screen.queryByText("add-plugin")).not.toBeInTheDocument();
  });

  it('OPB-REQ-F0703: state="done"のステップにチェックマークが表示される', () => {
    render(InstanceCreateProgress, { provisioning: runningProvisioning() });

    const initItem = screen.getByText("init").closest("li");
    expect(initItem?.querySelector('[data-testid="step-done"]')).toBeInTheDocument();
  });

  it('OPB-REQ-F0703: state="in_progress"のステップに実行中を示す表示がされる', () => {
    render(InstanceCreateProgress, { provisioning: runningProvisioning() });

    const prepareDbItem = screen.getByText("prepare-db").closest("li");
    expect(prepareDbItem?.querySelector('[data-testid="step-in-progress"]')).toBeInTheDocument();
  });

  it('OPB-REQ-F0708: state="failed"のステップにエラー表示がされ、messageが表示される', () => {
    const provisioning = {
      status: "failed" as const,
      steps: [
        { name: "init", state: "done" },
        { name: "add-plugin", state: "done" },
        { name: "generate", state: "done" },
        { name: "prepare-db", state: "done" },
        { name: "docker compose build", state: "failed" },
        { name: "migrate", state: "pending" },
        { name: "docker compose up -d", state: "pending" },
        { name: "check", state: "pending" },
      ],
      message: "docker compose build に失敗しました",
    };
    render(InstanceCreateProgress, { provisioning });

    const failedItem = screen.getByText("docker compose build").closest("li");
    expect(failedItem?.querySelector('[data-testid="step-failed"]')).toBeInTheDocument();
    expect(screen.getByText("docker compose build に失敗しました")).toBeInTheDocument();
  });

  it("OPB-REQ-F0708: failedのステップより後ろのステップはpendingのまま変化しない", () => {
    const provisioning = {
      status: "failed" as const,
      steps: [
        { name: "init", state: "done" },
        { name: "add-plugin", state: "done" },
        { name: "generate", state: "done" },
        { name: "prepare-db", state: "done" },
        { name: "docker compose build", state: "failed" },
        { name: "migrate", state: "pending" },
        { name: "docker compose up -d", state: "pending" },
        { name: "check", state: "pending" },
      ],
      message: "docker compose build に失敗しました",
    };
    render(InstanceCreateProgress, { provisioning });

    const migrateItem = screen.getByText("migrate").closest("li");
    expect(migrateItem?.querySelector('[data-testid="step-done"]')).not.toBeInTheDocument();
    expect(migrateItem?.querySelector('[data-testid="step-in-progress"]')).not.toBeInTheDocument();
    expect(migrateItem?.querySelector('[data-testid="step-failed"]')).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0705: status=runningの場合「作成中止」ボタンが表示され、押下でonCancel" +
    "が呼ばれる", async () => {
    const onCancel = vi.fn();
    render(InstanceCreateProgress, {
      provisioning: runningProvisioning(),
      onCancel,
      onKeep: vi.fn(),
      onDiscard: vi.fn(),
      onAcknowledge: vi.fn(),
    });

    await fireEvent.click(screen.getByRole("button", { name: "作成中止" }));

    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0711, 18-DESIGN-provisioning-failure-recovery.md: status=failedの場合" +
    "「維持して終了」ボタンが表示され、押下で即座にonKeepが呼ばれる（確認ダイアログは" +
    "挟まない）", async () => {
    const provisioning = {
      status: "failed" as const,
      steps: [{ name: "init", state: "failed" }],
      message: "init に失敗しました",
    };
    const onKeep = vi.fn();
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep,
      onDiscard: vi.fn(),
      onAcknowledge: vi.fn(),
    });

    await fireEvent.click(screen.getByRole("button", { name: "維持して終了" }));

    expect(onKeep).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0706, 18-DESIGN-provisioning-failure-recovery.md: status=failedの場合" +
    "「破棄して終了」ボタン押下では即座にonDiscardを呼ばず、確認ダイアログを開く。" +
    "ダイアログの「実行」押下でのみonDiscardが呼ばれる", async () => {
    const provisioning = {
      status: "failed" as const,
      steps: [{ name: "init", state: "failed" }],
      message: "init に失敗しました",
      display_name: "新規Redmine",
    };
    const onDiscard = vi.fn();
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep: vi.fn(),
      onDiscard,
      onAcknowledge: vi.fn(),
    });

    await fireEvent.click(screen.getByRole("button", { name: "破棄して終了" }));
    expect(onDiscard).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toHaveTextContent("新規Redmine");

    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    expect(onDiscard).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0706(境界値), 2026-10-01追加: 確認ダイアログの「キャンセル」を選んだ場合、" +
    "onDiscardを呼ばずダイアログを閉じるのみで他の状態は変化しない（TEST-MATRIX.md未カバー" +
    "観点、OPB #8）", async () => {
    const provisioning = {
      status: "failed" as const,
      steps: [{ name: "init", state: "failed" }],
      message: "init に失敗しました",
      display_name: "新規Redmine",
    };
    const onDiscard = vi.fn();
    const onKeep = vi.fn();
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep,
      onDiscard,
      onAcknowledge: vi.fn(),
    });

    await fireEvent.click(screen.getByRole("button", { name: "破棄して終了" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "キャンセル" }));

    expect(onDiscard).not.toHaveBeenCalled();
    expect(onKeep).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    // 「破棄して終了」ボタンは引き続き表示され、再度確認ダイアログを開ける
    expect(screen.getByRole("button", { name: "破棄して終了" })).toBeInTheDocument();
  });

  it("18-DESIGN-provisioning-failure-recovery.md: detailが真値の場合のみ「詳細を見る」" +
    "ボタンが表示され、クリックで技術的な出力が開閉トグルされる", async () => {
    const provisioning = {
      status: "failed" as const,
      steps: [{ name: "docker compose build", state: "failed" }],
      message: "docker compose build に失敗しました",
      detail: "ERROR: bundle install failed\nsolid_queue requires rails >= 7.0.3.1",
    };
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep: vi.fn(),
      onDiscard: vi.fn(),
      onAcknowledge: vi.fn(),
    });

    expect(screen.queryByText("bundle install failed", { exact: false })).not.toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "詳細を見る" }));

    expect(screen.getByText("bundle install failed", { exact: false })).toBeInTheDocument();
  });

  it("18-DESIGN-provisioning-failure-recovery.md: detailが無い（cancelled等）場合は" +
    "「詳細を見る」ボタン自体が表示されない", () => {
    const provisioning = {
      status: "cancelled" as const,
      steps: [],
      message: null,
    };
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep: vi.fn(),
      onDiscard: vi.fn(),
      onAcknowledge: vi.fn(),
    });

    expect(screen.queryByRole("button", { name: "詳細を見る" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0704, 2026-09-01変更: status=succeededの場合も他の状態と同じ作成条件・" +
    "全件doneのステップ一覧が表示され、専用の別構成（result由来の概要）は表示されない", async () => {
    const provisioning = runningProvisioning({
      status: "succeeded",
      steps: [
        { name: "init", state: "done" },
        { name: "check", state: "done" },
      ],
      result: {
        display_name: "新規Redmine",
        host_id: "host-a",
        product: "redmine",
        version: "6.1.4",
        url: "http://host-a.example.com/redmine-foo",
      },
    });
    const onAcknowledge = vi.fn();
    render(InstanceCreateProgress, {
      provisioning,
      onCancel: vi.fn(),
      onKeep: vi.fn(),
      onDiscard: vi.fn(),
      onAcknowledge,
    });

    // 作成条件は他の状態と同じdlで表示される（runningProvisioning()の既定値）
    expect(screen.getByText("新規Redmine")).toBeInTheDocument();
    expect(screen.getByText("library/redmine:6.1.4")).toBeInTheDocument();
    // ステップ一覧は表示される（廃止したのはresult由来の別構成の概要のみ）
    expect(screen.getByRole("list")).toBeInTheDocument();
    expect(screen.getAllByTestId("step-done")).toHaveLength(2);
    // result由来のURL（このコンポーネントでは今回描画しない）は表示されない
    expect(screen.queryByText("http://host-a.example.com/redmine-foo")).not.toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "OK" }));

    expect(onAcknowledge).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0704, 2026-09-01追加: status=succeededの場合、started_atからの所要時間の" +
    "目安が「所要時間」ラベルで表示される（成功状態へ切り替わった時点の差分でよい）", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-01T00:01:30.000Z"));

    render(InstanceCreateProgress, {
      provisioning: runningProvisioning({
        status: "succeeded",
        started_at: "2026-09-01T00:00:00.000Z",
      }),
    });

    expect(screen.getByText("所要時間", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("1分30秒", { exact: false })).toBeInTheDocument();
  });

  // OPB #154: 成功後もポーリングが同じ成功状態を新しいオブジェクトとして返し続けるため、
  // 同じ成功状態で再描画されても所要時間を取り直さないこと（15-DESIGN-instance-provisioning.md）。
  it("OPB-REQ-F0704（#154）: 実行中から成功へ切り替わった後、同じ成功状態で再描画されても" +
    "所要時間は切り替わった時点の値のまま変わらない", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-01T00:01:00.000Z"));
    const startedAt = "2026-09-01T00:00:00.000Z";

    const { rerender } = render(InstanceCreateProgress, {
      provisioning: runningProvisioning({ started_at: startedAt }),
    });

    vi.setSystemTime(new Date("2026-09-01T00:01:02.000Z"));
    await rerender({ provisioning: runningProvisioning({ status: "succeeded", started_at: startedAt }) });
    expect(screen.getByText("1分2秒", { exact: false })).toBeInTheDocument();

    vi.setSystemTime(new Date("2026-09-01T00:01:07.000Z"));
    await rerender({ provisioning: runningProvisioning({ status: "succeeded", started_at: startedAt }) });

    expect(screen.getByText("1分2秒", { exact: false })).toBeInTheDocument();
    expect(screen.queryByText("1分7秒", { exact: false })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0704（#154）: 最初から成功状態で描画した後、同じ成功状態で再描画されても" +
    "所要時間は描画した時点の値のまま変わらない", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-01T00:01:30.000Z"));
    const startedAt = "2026-09-01T00:00:00.000Z";

    const { rerender } = render(InstanceCreateProgress, {
      provisioning: runningProvisioning({ status: "succeeded", started_at: startedAt }),
    });
    expect(screen.getByText("1分30秒", { exact: false })).toBeInTheDocument();

    vi.setSystemTime(new Date("2026-09-01T00:01:35.000Z"));
    await rerender({ provisioning: runningProvisioning({ status: "succeeded", started_at: startedAt }) });

    expect(screen.getByText("1分30秒", { exact: false })).toBeInTheDocument();
    expect(screen.queryByText("1分35秒", { exact: false })).not.toBeInTheDocument();
  });
  // OPB-REQ-F0713・F0712（#20）: 成功＋警告（publish_warning）の場合の表示。
  // 1D-DESIGN-proxyhub.md「5.7 フロントエンド」: publish_warningが真の場合、messageを警告として
  // 失敗時と視覚的に区別して表示し、既存の「詳細を見る」トグルを再利用してdetailを確認できる。
  function succeededProvisioning(overrides: Record<string, unknown> = {}) {
    return runningProvisioning({
      status: "succeeded",
      steps: [
        { name: "check", state: "done" },
        { name: "公開設定", state: "failed" },
      ],
      ...overrides,
    });
  }

  function renderWithCallbacks(provisioning: Record<string, unknown>) {
    render(InstanceCreateProgress, {
      provisioning: provisioning as unknown as ComponentProps<
        typeof InstanceCreateProgress
      >["provisioning"],
      onCancel: vi.fn(),
      onKeep: vi.fn(),
      onDiscard: vi.fn(),
      onAcknowledge: vi.fn(),
    });
  }

  it("OPB-REQ-F0713: status=succeededかつpublish_warning=trueでdetailがある場合、" +
    "「OK」と並んで「詳細を見る」ボタンが表示され、クリックで失敗の理由が展開される", async () => {
    renderWithCallbacks(
      succeededProvisioning({
        publish_warning: true,
        message: "公開設定の追加に失敗したため、手作業で公開設定を行う必要があります",
        detail: "configtest failed: AH00526: Syntax error",
      }),
    );

    expect(screen.getByRole("button", { name: "OK" })).toBeInTheDocument();
    expect(screen.queryByText("AH00526", { exact: false })).not.toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "詳細を見る" }));

    expect(screen.getByText("AH00526", { exact: false })).toBeInTheDocument();
  });

  it("OPB-REQ-F0712（境界値）: status=succeededかつpublish_warning=trueでもdetailが無い" +
    "（未設定ホストの手作業案内）場合は「詳細を見る」ボタンを表示しない", () => {
    renderWithCallbacks(
      succeededProvisioning({
        steps: [{ name: "check", state: "done" }],
        publish_warning: true,
        message: "公開設定は手作業で行う必要があります",
        detail: null,
      }),
    );

    expect(screen.getByText("公開設定は手作業で行う必要があります")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "詳細を見る" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0704（境界値）: 警告を伴わない成功（publish_warning=false）では、detailが" +
    "あっても「詳細を見る」ボタンを表示しない", () => {
    renderWithCallbacks(
      succeededProvisioning({
        steps: [{ name: "check", state: "done" }],
        publish_warning: false,
        message: null,
        detail: "some technical output",
      }),
    );

    expect(screen.queryByRole("button", { name: "詳細を見る" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0713・F0712: publish_warning=trueの成功状態のmessageは警告（data-tone=warning）" +
    "として表示される", () => {
    renderWithCallbacks(
      succeededProvisioning({
        publish_warning: true,
        message: "公開設定の追加に失敗したため、手作業で公開設定を行う必要があります",
        detail: "configtest failed",
      }),
    );

    expect(screen.getByTestId("provisioning-message")).toHaveAttribute("data-tone", "warning");
  });

  it("OPB-REQ-F0708（回帰確認）: status=failedのmessageはエラー（data-tone=error）として" +
    "表示され、警告とは区別される", () => {
    renderWithCallbacks(
      runningProvisioning({
        status: "failed",
        steps: [{ name: "docker compose build", state: "failed" }],
        message: "docker compose build に失敗しました",
      }),
    );

    expect(screen.getByTestId("provisioning-message")).toHaveAttribute("data-tone", "error");
  });
});
