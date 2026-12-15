// PluginReflectProgress の単体テスト
// 対応要件: OPB-REQ-F0812, F0814, F0817, F0820
//
// PluginReflectProgress.svelte（1G-DESIGN-plugin-management.md 2.4節）の想定する仕様
// （STEP4実装の仕様）:
//   - props: `job: PluginReflectState`（status≠idle）、コールバック`onCancel`・`onClose`・
//     `onAcknowledge`
//   - タイトル: running「プラグインを反映中」、succeeded「反映が完了しました」、
//     failed「反映に失敗しました」、cancelled「反映を中止しました」
//   - 対象（display_name・host_id）と変更内容（reservations。種別バッジ「追加」「更新」
//     「削除」と名前、`data-testid="reflect-reservation"`）、経過時間（「経過時間」、終了後は
//     「所要時間」）を表示する
//   - ステップ一覧は`data-testid="reflect-step"`の行。state=doneは`step-done`、
//     in_progressは実行中なら`step-in-progress`（実行中…）、終了後なら`step-interrupted`（中断）、failedは`step-failed`、pendingは実行中なら「—」、
//     終了後は「実行せず」。rollback=trueの行は`data-rollback="true"`を付けて背景色を変える
//   - failed/cancelled: message、「詳細を見る」（detailが真値の場合のみ。開閉で
//     `data-testid="reflect-detail"`の<pre>）、インスタンスの状態（`data-testid="instance-state"`。
//     was_running=trueなら「稼働中（反映前の状態に戻しました）」、falseなら「停止中（反映前の
//     状態のまま）」。復元のステップが失敗している場合は表示しない）、「予約はそのまま残って
//     います。」、「閉じる」（onClose）
//   - succeeded: 「OK」（onAcknowledge）
//   - running: 「反映中止」（onCancel）
//   - 表示する文字列はすべてテキストとして埋め込む（{@html}を使わない）

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/svelte";
import PluginReflectProgress from "./PluginReflectProgress.svelte";
import type { PluginReflectState } from "../../stores/backgroundOperations";

function job(overrides: Partial<PluginReflectState> = {}): PluginReflectState {
  return {
    status: "running",
    target_id: "primary",
    display_name: "本番Redmine",
    host_id: "redmine-host-1",
    reservations: [
      { kind: "delete", name: "bar", url: null, ref: null },
      { kind: "add", name: "foo", url: "https://example.com/foo.git", ref: null },
      { kind: "update", name: "baz", url: "https://example.com/baz.git", ref: "v2" },
    ],
    steps: [
      { name: "docker compose stop", state: "done", rollback: false },
      { name: "バックアップ（DB・プラグイン構成）", state: "done", rollback: false },
      { name: "docker compose build", state: "in_progress", rollback: false },
      { name: "migrate", state: "pending", rollback: false },
    ],
    message: null,
    detail: null,
    was_running: true,
    restored: false,
    started_at: new Date(Date.now() - 65_000).toISOString(),
    ...overrides,
  };
}

const failedSteps = [
  { name: "docker compose stop", state: "done", rollback: false },
  { name: "docker compose build", state: "failed", rollback: false },
  { name: "migrate", state: "pending", rollback: false },
  { name: "ロールバック（DB・プラグイン構成を反映前へ復元）", state: "done", rollback: true },
  { name: "docker compose up -d（反映前の状態で再起動）", state: "done", rollback: true },
  { name: "バックアップ破棄", state: "done", rollback: true },
] as PluginReflectState["steps"];

afterEach(() => {
  vi.useRealTimers();
});

describe("PluginReflectProgress", () => {
  it.each([
    ["running", "プラグインを反映中"],
    ["succeeded", "反映が完了しました"],
    ["failed", "反映に失敗しました"],
    ["cancelled", "反映を中止しました"],
  ] as const)("OPB-REQ-F0812: status=%sのタイトルは「%s」", (status, title) => {
    render(PluginReflectProgress, { job: job({ status }) });
    expect(screen.getByRole("heading", { name: title })).toBeInTheDocument();
  });

  it("OPB-REQ-F0812: 対象・変更内容（種別と名前）・経過時間を表示する", () => {
    render(PluginReflectProgress, { job: job() });
    expect(screen.getByText("本番Redmine")).toBeInTheDocument();
    expect(screen.getByText("redmine-host-1")).toBeInTheDocument();
    const rows = screen.getAllByTestId("reflect-reservation");
    expect(rows.map((r) => r.textContent?.replace(/\s+/g, ""))).toEqual(["削除bar", "追加foo", "更新baz"].map((t) => expect.stringContaining(t)));
    expect(screen.getByText(/経過時間/)).toBeInTheDocument();
  });

  it("OPB-REQ-F0812: ステップの状態を表示し、実行中の未実行ステップは「—」", () => {
    render(PluginReflectProgress, { job: job() });
    const steps = screen.getAllByTestId("reflect-step");
    expect(steps).toHaveLength(4);
    expect(within(steps[0]).getByTestId("step-done")).toBeInTheDocument();
    expect(within(steps[2]).getByTestId("step-in-progress")).toBeInTheDocument();
    expect(within(steps[3]).getByText("—")).toBeInTheDocument();
  });

  it("OPB-REQ-F0817: 失敗後は未実行ステップを「実行せず」とし、復元のステップを区別して表示する", () => {
    render(PluginReflectProgress, { job: job({ status: "failed", steps: failedSteps, restored: true }) });
    const steps = screen.getAllByTestId("reflect-step");
    expect(within(steps[1]).getByTestId("step-failed")).toBeInTheDocument();
    expect(within(steps[2]).getByText("実行せず")).toBeInTheDocument();
    expect(steps.filter((s) => s.getAttribute("data-rollback") === "true")).toHaveLength(3);
    expect(steps[0].getAttribute("data-rollback")).not.toBe("true");
  });

  it("OPB-REQ-F0820: 失敗時はmessageと「詳細を見る」（開閉）を表示する", async () => {
    render(PluginReflectProgress, {
      job: job({
        status: "failed",
        steps: failedSteps,
        message: "docker compose build に失敗しました",
        detail: "ERROR: failed to solve: process did not complete",
        restored: true,
      }),
    });
    expect(screen.getByText("docker compose build に失敗しました")).toBeInTheDocument();
    expect(screen.queryByTestId("reflect-detail")).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "詳細を見る" }));
    expect(screen.getByTestId("reflect-detail")).toHaveTextContent("ERROR: failed to solve");
    await fireEvent.click(screen.getByRole("button", { name: "詳細を閉じる" }));
    expect(screen.queryByTestId("reflect-detail")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0820: detailが無ければ「詳細を見る」を表示しない", () => {
    render(PluginReflectProgress, { job: job({ status: "failed", steps: failedSteps, message: "x" }) });
    expect(screen.getByText("x")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "詳細を見る" })).not.toBeInTheDocument();
  });

  it.each([
    [true, "稼働中（反映前の状態に戻しました）"],
    [false, "停止中（反映前の状態のまま）"],
  ])("OPB-REQ-F0817: 失敗・中止時のインスタンスの状態（was_running=%s）", (wasRunning, text) => {
    render(PluginReflectProgress, {
      job: job({ status: "cancelled", steps: failedSteps, was_running: wasRunning, restored: true }),
    });
    expect(screen.getByTestId("instance-state")).toHaveTextContent(text);
    expect(screen.getByText("予約はそのまま残っています。")).toBeInTheDocument();
  });

  it("OPB-REQ-F0817: 復元のステップが失敗した場合はインスタンスの状態を表示しない", () => {
    const steps = failedSteps!.map((s) =>
      s.name.startsWith("ロールバック") ? { ...s, state: "failed" as const } : s,
    );
    render(PluginReflectProgress, {
      job: job({ status: "failed", steps, message: "手作業での確認が必要です" }),
    });
    expect(screen.getByText("手作業での確認が必要です")).toBeInTheDocument();
    expect(screen.queryByTestId("instance-state")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0813: 実行中のステップが残ったまま失敗した場合（agentとの通信断）はインスタンスの状態を表示しない", () => {
    const message =
      "opbase-agentと通信できない状態が10分間続いたため、反映の状態を確認できなくなりました。インスタンスの状態を確認してください。";
    render(PluginReflectProgress, {
      job: job({ status: "failed", message }),
    });
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.queryByTestId("instance-state")).not.toBeInTheDocument();
    expect(screen.getByText("予約はそのまま残っています。")).toBeInTheDocument();
  });

  it("OPB-REQ-F0812: 終了後に実行中のまま残ったステップは「中断」と表示し、「実行中…」とは表示しない", () => {
    render(PluginReflectProgress, {
      job: job({ status: "failed", message: "opbase-agentで反映ジョブが見つかりません" }),
    });
    const row = screen
      .getAllByTestId("reflect-step")
      .find((el) => el.textContent?.includes("docker compose build"));
    expect(row).toBeDefined();
    expect(within(row as HTMLElement).getByText("中断")).toBeInTheDocument();
    expect(within(row as HTMLElement).queryByText("実行中…")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0812: 実行中は実行中のステップを「実行中…」と表示する", () => {
    render(PluginReflectProgress, { job: job() });
    const row = screen
      .getAllByTestId("reflect-step")
      .find((el) => el.textContent?.includes("docker compose build"));
    expect(within(row as HTMLElement).getByText("実行中…")).toBeInTheDocument();
    expect(within(row as HTMLElement).queryByText("中断")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0814: 実行中は「反映中止」でonCancelを呼ぶ", async () => {
    const onCancel = vi.fn();
    render(PluginReflectProgress, { job: job(), onCancel });
    await fireEvent.click(screen.getByRole("button", { name: "反映中止" }));
    expect(onCancel).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "閉じる" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0817: 失敗・中止時は「閉じる」でonCloseを呼ぶ", async () => {
    const onClose = vi.fn();
    render(PluginReflectProgress, { job: job({ status: "failed", steps: failedSteps }), onClose });
    await fireEvent.click(screen.getByRole("button", { name: "閉じる" }));
    expect(onClose).toHaveBeenCalledOnce();
    expect(screen.queryByRole("button", { name: "反映中止" })).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0812: 成功時は所要時間と「OK」を表示し、OKでonAcknowledgeを呼ぶ", async () => {
    const onAcknowledge = vi.fn();
    const done = job().steps!.map((s) => ({ ...s, state: "done" as const }));
    render(PluginReflectProgress, { job: job({ status: "succeeded", steps: done }), onAcknowledge });
    expect(screen.getByText(/所要時間/)).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "OK" }));
    expect(onAcknowledge).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0820: messageやステップ名に含まれるHTMLはテキストとして表示する", () => {
    const { container } = render(PluginReflectProgress, {
      job: job({
        status: "failed",
        steps: [{ name: "add-plugin <b>x</b>", state: "failed", rollback: false }],
        message: '<img src=x onerror="alert(1)">',
      }),
    });
    expect(screen.getByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
  });
});
