// ConfirmDialog の単体テスト
// 対応要件: OPB-REQ-F0705, F0706
//
// ConfirmDialog.svelte（新設。20-DESIGN-INTERNAL.md「内部設計（追加6）」
// #### lib/components/ConfirmDialog.svelte」参照。手組みTailwindモーダル、
// `flowbite-svelte`は使わない。このプロジェクト最初のモーダルUI）の想定する仕様
// （STEP4実装の仕様。設計書には詳細なテストケース一覧が無いため、STEP3実装者の
// 合理的な仮定として以下を定める）:
//   - props: `open: boolean`（既定false）、`title: string`（既定"この内容で作成します"、
//     18-DESIGN-provisioning-failure-recovery.md参照。「破棄して終了」用ダイアログへ
//     再利用するための汎用化で追加、既存呼び出し元は無変更で済むようデフォルト値を持つ）、
//     `summary?: { display_name: string; host_id: string; product: string;
//     base_image: string; relative_url_root: string }`（既存、任意化）、
//     `message?: string`（新設、`summary`の代わりに単純な警告文を表示する）、
//     `onConfirm: () => void`、`onCancel: () => void`（コールバックprops。2026-08-29修正:
//     当初`on:confirm`/`on:cancel`カスタムイベント+`component.$on()`で検証する設計
//     だったが、Svelte 5では`component.$on()`が廃止されており動作しないことが
//     `VersionTagCombobox.svelte`の動作確認時に判明したため、コールバックprops方式へ
//     変更した）
//   - `open`がfalseの間は何も描画しない（`role="dialog"`が存在しない）
//   - `open`がtrueの間、`role="dialog"`のオーバーレイ内に`title`を見出しとして表示する。
//     `summary`が渡された場合はその各値をテキストとして表示し（従来のdl表示）、
//     `summary`が無く`message`が渡された場合は`message`をそのままテキストとして表示する。
//     いずれの場合も「実行」「キャンセル」ボタンを持つ
//   - 「実行」押下で`onConfirm()`を呼ぶ
//   - 「キャンセル」押下で`onCancel()`を呼ぶ

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/svelte";
import ConfirmDialog from "./ConfirmDialog.svelte";

const summary = {
  display_name: "新規Redmine",
  host_id: "host-a",
  product: "redmine",
  base_image: "library/redmine:6.1.4",
  relative_url_root: "/redmine-foo",
};

describe("ConfirmDialog", () => {
  it("OPB-REQ-F0705: open=falseの場合ダイアログが描画されない", () => {
    render(ConfirmDialog, { open: false, summary });

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0705: open=trueの場合、概要情報とボタンが表示される", () => {
    render(ConfirmDialog, { open: true, summary });

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("新規Redmine");
    expect(dialog).toHaveTextContent("host-a");
    expect(dialog).toHaveTextContent("library/redmine:6.1.4");
    expect(dialog).toHaveTextContent("/redmine-foo");
    expect(screen.getByRole("button", { name: "実行" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "キャンセル" })).toBeInTheDocument();
  });

  it("OPB-REQ-F0705: 「実行」押下でonConfirmが呼ばれる", async () => {
    const onConfirm = vi.fn();
    render(ConfirmDialog, { open: true, summary, onConfirm, onCancel: vi.fn() });

    await fireEvent.click(screen.getByRole("button", { name: "実行" }));

    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0705: 「キャンセル」押下でonCancelが呼ばれる", async () => {
    const onCancel = vi.fn();
    render(ConfirmDialog, { open: true, summary, onConfirm: vi.fn(), onCancel });

    await fireEvent.click(screen.getByRole("button", { name: "キャンセル" }));

    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("OPB-REQ-F0706, 18-DESIGN-provisioning-failure-recovery.md: summaryの代わりに" +
    "messageを渡した場合、dlではなくmessageの文言がそのまま表示される", () => {
    render(ConfirmDialog, {
      open: true,
      title: "ワークスペースを破棄します",
      message: "ワークスペース『新規Redmine』が削除されます。本当によろしいですか",
      onConfirm: vi.fn(),
      onCancel: vi.fn(),
    });

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("ワークスペースを破棄します");
    expect(dialog).toHaveTextContent(
      "ワークスペース『新規Redmine』が削除されます。本当によろしいですか",
    );
    // 既存のdl表示（summary由来のフィールドラベル）は描画されない
    expect(screen.queryByText("表示名")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "実行" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "キャンセル" })).toBeInTheDocument();
  });

  it("18-DESIGN-provisioning-failure-recovery.md: titleを渡さない既存の呼び出し方でも" +
    "従来通り「この内容で作成します」が表示される（デフォルト値による後方互換）", () => {
    render(ConfirmDialog, { open: true, summary });

    expect(screen.getByRole("dialog")).toHaveTextContent("この内容で作成します");
  });
});
