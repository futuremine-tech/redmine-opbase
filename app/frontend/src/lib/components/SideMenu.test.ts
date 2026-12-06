// SideMenu の単体テスト
// 対応要件: OPB-REQ-F0405, OPB-REQ-F0508〜F0511
//
// SideMenu.svelte（拡張、OPB-REQ-F0508）の想定する仕様（STEP4実装の仕様）:
//   - 既存の`items`プロップ（静的メニュー、Home等）は変更なし
//   - `../../stores/targets`の`targets`ストアを購読し、`host_id`のユニーク値から
//     「ホスト」ラベル＋選択可能なホスト一覧を末尾へ描画する（OPB-REQ-F0508）
//     - ラベルは`screen.getByText("ホスト")`で取得できるテキストとして常に表示する
//       （登録ホストが0件の場合の特別扱いはしない。primaryインスタンスが最低1件必須
//       （OPB-REQ-F0001）のため、実運用でホスト0件の状態は発生しない）
//     - 各ホストは`role="button"`、アクセシブルネーム=host_idの要素として描画する
//       （実URLへの遷移を伴わないローカルな選択状態変更のため、`<a href>`ではなく
//       `<button>`とする）
//     - 同じhost_idを持つtargetsが複数あっても、ホストは重複せず1つだけ表示する
//   - `../../stores/hostSelection`の`hostSelection`ストア（`string | null`、既定null）を
//     直接importし、ホスト押下時に`hostSelection.set(hostId)`を呼ぶ
//   - 「Home」（`items`の`id === "home"`要素）押下時は`hostSelection.set(null)`を呼ぶ
//     （既存のhref遷移とは独立に、選択状態のリセットを行う）
//   - 旧来の「登録済みインスタンスへのショートカット」（OPB-REQ-F0505）は廃止済みのため、
//     `targets`ストアの内容をインスタンスへのリンクとしては描画しない
//   - 選択中の視認性（2026-08-23追加、実機確認でのユーザー指摘）: `hostSelection`ストアの
//     現在値と一致する項目（「Home」の`<a>`、またはホストの`<button>`）へ
//     `aria-current="true"`を付与する。一致しない項目には付与しない
//
// インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」#### lib/components/
// SideMenu.svelte」参照、OPB-REQ-F0701）で追加:
//   - 「操作」ラベルセクションを追加し、その下に「新規作成」という単一の項目（`<button>`）を
//     配置する（実URL遷移を伴わないローカルな画面切り替えのため、`<a href>`ではなく
//     `<button>`とする、ホスト一覧項目と同じ方針）
//   - 「新規作成」押下で`../../stores/currentView`の`currentView.set("instanceCreate")`を
//     呼ぶ

import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/svelte";
import { get } from "svelte/store";
import type { MenuItem } from "../menu.config";

interface MockTarget {
  id: string;
  host_id: string;
  display_name: string;
}

const { mockTargetsStore, setMockTargets } = vi.hoisted(() => {
  let value: MockTarget[] = [];
  let listeners: Array<(v: MockTarget[]) => void> = [];
  const store = {
    subscribe(fn: (v: MockTarget[]) => void) {
      fn(value);
      listeners.push(fn);
      return () => {
        listeners = listeners.filter((l) => l !== fn);
      };
    },
  };
  const setMockTargets = (v: MockTarget[]) => {
    value = v;
    listeners.forEach((fn) => fn(value));
  };
  return { mockTargetsStore: store, setMockTargets };
});

vi.mock("../../stores/targets", () => ({
  targets: mockTargetsStore,
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

import SideMenu from "./SideMenu.svelte";
import { hostSelection } from "../../stores/hostSelection";
import { currentView } from "../../stores/currentView";

const homeItem: MenuItem = { id: "home", label: "Home", path: "/" };

beforeEach(() => {
  setMockTargets([]);
  hostSelection.set(null);
  currentView.set("home");
});

describe("SideMenu", () => {
  it("OPB-REQ-F0405: menuItems配列の順序どおりにメニュー項目が描画される", () => {
    const items = [homeItem, { id: "second", label: "Second", path: "/second" }];
    render(SideMenu, { items });

    const nav = screen.getByRole("navigation");
    const labels = Array.from(nav.querySelectorAll("a")).map((el) => el.textContent?.trim());
    expect(labels).toEqual(["Home", "Second"]);
  });

  it("OPB-REQ-F0508: targetsのhost_idのユニーク値から「ホスト」ラベル配下に一覧が描画される", () => {
    setMockTargets([
      { id: "t1", host_id: "host-a", display_name: "A" },
      { id: "t2", host_id: "host-b", display_name: "B" },
    ]);
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByText("ホスト")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "host-a" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "host-b" })).toBeInTheDocument();
  });

  it("OPB-REQ-F0508: 同じhost_idを持つ複数targetsがあってもホストは重複表示されない", () => {
    setMockTargets([
      { id: "t1", host_id: "host-a", display_name: "A" },
      { id: "t2", host_id: "host-a", display_name: "B" },
    ]);
    render(SideMenu, { items: [homeItem] });

    expect(screen.getAllByRole("button", { name: "host-a" })).toHaveLength(1);
  });

  it("OPB-REQ-F0508: ホスト名を押下するとhostSelectionストアが該当ホストIDに更新される", async () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    render(SideMenu, { items: [homeItem] });

    await fireEvent.click(screen.getByRole("button", { name: "host-a" }));

    expect(get(hostSelection)).toBe("host-a");
  });

  it("OPB-REQ-F0511: 「Home」を押下するとhostSelectionストアがnullへ戻る", async () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    hostSelection.set("host-a");
    render(SideMenu, { items: [homeItem] });

    await fireEvent.click(screen.getByRole("link", { name: "Home" }));

    expect(get(hostSelection)).toBeNull();
  });

  it("OPB-REQ-F0505（廃止）: targetsストアの内容をインスタンスへのリンクとしては描画しない", () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "Instance A" }]);
    render(SideMenu, { items: [homeItem] });

    expect(screen.queryByRole("link", { name: "Instance A" })).not.toBeInTheDocument();
  });

  it("選択中のホストのボタンにaria-current=trueが付与される（他のホスト・Homeには付与されない）", () => {
    setMockTargets([
      { id: "t1", host_id: "host-a", display_name: "A" },
      { id: "t2", host_id: "host-b", display_name: "B" },
    ]);
    hostSelection.set("host-a");
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByRole("button", { name: "host-a" })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(screen.getByRole("button", { name: "host-b" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("link", { name: "Home" })).not.toHaveAttribute("aria-current");
  });

  it("hostSelectionがnull（Home選択中）のとき、「Home」にaria-current=trueが付与される", () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    hostSelection.set(null);
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("button", { name: "host-a" })).not.toHaveAttribute("aria-current");
  });

  it("回帰テスト（2026-08-23実機確認）: 描画後にhostSelectionが変化した場合も、Homeの" +
    "aria-currentが正しく更新される（描画前に値を確定させるテストでは検出できない）", async () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    hostSelection.set(null);
    render(SideMenu, { items: [homeItem] });
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "true");

    await fireEvent.click(screen.getByRole("button", { name: "host-a" }));

    expect(screen.getByRole("link", { name: "Home" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("button", { name: "host-a" })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  // ---- インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ----
  // 対応要件: OPB-REQ-F0701

  it('OPB-REQ-F0701: 「操作」ラベルの下に「新規作成」項目が表示される', () => {
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByText("操作")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "新規作成" })).toBeInTheDocument();
  });

  it('OPB-REQ-F0701: 「新規作成」押下でcurrentViewストアが"instanceCreate"になる', async () => {
    render(SideMenu, { items: [homeItem] });

    await fireEvent.click(screen.getByRole("button", { name: "新規作成" }));

    expect(get(currentView)).toBe("instanceCreate");
  });

  it("バグ修正（2026-09-01、実機確認で判明）: currentViewが\"instanceCreate\"のとき、" +
    "hostSelectionがnullでも「Home」にaria-current=trueが付与されず、代わりに" +
    "「新規作成」に付与される", () => {
    hostSelection.set(null);
    currentView.set("instanceCreate");
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByRole("link", { name: "Home" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("button", { name: "新規作成" })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  it("バグ修正（2026-09-01）: currentViewが\"home\"のとき「新規作成」にはaria-currentが" +
    "付与されない", () => {
    hostSelection.set(null);
    currentView.set("home");
    render(SideMenu, { items: [homeItem] });

    expect(screen.getByRole("button", { name: "新規作成" })).not.toHaveAttribute("aria-current");
  });

  it("バグ修正（実機確認で判明）: 新規作成画面表示中（currentView===\"instanceCreate\"）に" +
    "ホストを押下すると、hostSelectionの更新に加えてcurrentViewが\"home\"に戻る" +
    "（App.svelteはcurrentViewのみでHome/InstanceCreateを出し分けるため、これが無いと" +
    "画面がInstanceCreateのまま切り替わらない）", async () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    currentView.set("instanceCreate");
    render(SideMenu, { items: [homeItem] });

    await fireEvent.click(screen.getByRole("button", { name: "host-a" }));

    expect(get(hostSelection)).toBe("host-a");
    expect(get(currentView)).toBe("home");
  });

  it("バグ修正（実機確認で判明）: ホスト選択中（hostSelectionが非null）に「新規作成」を" +
    "押下すると、currentViewの更新に加えてhostSelectionがnullに戻る（これが無いと" +
    "新規作成画面表示中も選択していたホストのボタンがハイライトされたままになる）", async () => {
    setMockTargets([{ id: "t1", host_id: "host-a", display_name: "A" }]);
    hostSelection.set("host-a");
    render(SideMenu, { items: [homeItem] });

    await fireEvent.click(screen.getByRole("button", { name: "新規作成" }));

    expect(get(currentView)).toBe("instanceCreate");
    expect(get(hostSelection)).toBeNull();
  });
});
