// InstanceList の単体テスト
// 対応要件: OPB-REQ-F0503, OPB-REQ-F0504, OPB-REQ-F0506, OPB-REQ-F0510
//
// InstanceList.svelte の想定する仕様（STEP4実装の仕様）:
//   - `export let host: string | null = null;`（新設、OPB-REQ-F0510）。非nullの場合、
//     `../../stores/targets` の `targets` ストアの内容を `host_id === host` でフィルタして
//     から描画する。既定null（未指定）の場合は従来通り全件描画する（回帰なし）
//   - `../../stores/targets` の `targets` ストアを購読し、1行1インスタンスで描画する
//     （LogoutButton.svelte が `stores/session` を直接importするのと同じ流儀）
//   - 独立スクロール領域: `data-testid="instance-list-scroll"` を持つ要素が
//     `overflow-y-auto` クラスを持つ（上段メトリクスカードとは別にスクロールする、OPB-REQ-F0503）
//   - 各行: `data-testid="instance-row"`
//
// 列構成の変更（ユーザー指示による並び替え、2026-08-21確定。同日中に再度、所在・ホスト・
// パスをバージョン・イメージ名より前へ移動する形で再調整。2026-09-01: `locality`廃止に伴い
// 「所在」列を削除、16-DESIGN-locality-removal.md参照）:
//   列順: ロゴ(タイトル無し) / 表示名(タイトル無し) / ホスト / パス(NEW) /
//         バージョン / イメージ名(旧称: 稼働イメージ名) / 説明 / サービス / コンテナ稼働 / 詳細
//   - パス: `url`のpath部分のみを表示する（例: "https://redmine-a.example.com/redmine" ->
//     "/redmine"）。ホスト名・ポート・クエリ文字列は含まない。
//   - バージョン: `redmine_version`をそのまま表示する（2026-08-23変更、
//     04-REQUIREMENTS-CHANGE-enrichment-backfill-and-redmine-version.md参照。
//     target_image_tagへのopbase側フォールバックは行わない）。イメージ名は`image`を表示。
//     いずれも値がnullの間は「確認中」と表示
//   - サービス: `data-testid="service-state"` 要素。基本的には`service_state` の値に応じて
//     3値表示する
//       "normal"   -> data-state="normal"   + テキスト"正常"
//       "abnormal" -> data-state="abnormal" + テキスト"異常"
//       "unknown"  -> data-state="unknown"  + テキスト"不明"
//     ただし2026-08-23追加: `runtime_state === "stopped"`のときは`service_state`の値によらず
//     「異常」を表示する（05-REQUIREMENTS-CHANGE-service-state-override-on-stopped.md参照）。
//     `runtime_state === "unknown"`のときは上書きしない。
//   - コンテナ稼働: `data-testid="runtime-state"` 要素。ラベルは正常/停止/不明の3値
//     （"実行中"だったラベルは"正常"に変更。data-state属性の値(normal/abnormal/unknown)・
//     配色方針(緑/赤/グレー)は維持する）
//       "running" -> data-state="normal"   + テキスト"正常"
//       "stopped" -> data-state="abnormal" + テキスト"停止"
//       "unknown" -> data-state="unknown"  + テキスト"不明"
//   - 起動日時: `runtime_state === "running"` のときのみ `data-testid="started-at"` 要素が
//     コンテナ稼働の傍らに表示される。フォーマットは「YYYY/MM/DD HH:MM ～」
//     （例: "2026/08/20 02:05 ～"）。running以外では `started-at` 要素自体が存在しない。
//   - 説明: `data-testid="description-cell"` を持つセル。他列よりも広い表示幅とするため
//     Tailwindの`min-w-*`系クラスを持つ（具体的な値は実装に委ねる）
//   - ロゴ: `data-testid="instance-logo"` 要素。`product === "redmine"`/`"redmica"`のときは
//     `app/frontend/src/lib/assets/`配下の実画像（<img>）を表示し、それ以外（null・未知の値）は
//     テキストプレースホルダー（頭文字、無ければ"?"）を表示する。クリックすると
//     `window.open(target.url, "_blank")` が呼ばれる。列見出しのタイトルテキストは無し。
//   - 表示名: 列見出しのタイトルテキストは無し。
//   - 各行に「詳細」ボタン（`role="button"`、アクセシブルネーム"詳細"）を1つ持つ

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/svelte";
import { get } from "svelte/store";
import { currentView } from "../../stores/currentView";
import { selectedTarget } from "../../stores/selectedTarget";

interface MockTarget {
  id: string;
  host_id: string;
  display_name: string;
  description: string | null;
  image: string | null;
  target_image_tag: string | null;
  runtime_state: "running" | "stopped" | "unknown";
  // 以下、12-DESIGN / 20-DESIGN-INTERNAL「追加2」で新設されたフィールド。
  // GET /api/targets のレスポンスに含まれる想定（フィールド名はbackendのPydanticモデルに合わせる）。
  service_state: "normal" | "abnormal" | "unknown";
  started_at: string | null;
  product: "redmine" | "redmica" | null;
  // ロゴクリック遷移先。backendのTargetEntry.urlに対応するが、既存の`Target`型（targets.ts）には
  // まだ含まれていない（これまでロゴ機能が無く未使用だったため）。ロゴクリック時に必要なため、
  // ここで初めてテスト側の型へ追加する。
  url: string;
  // 20-DESIGN-INTERNAL.md「内部設計（追加3）」で新設。RDCが実イメージから検出した実バージョン。
  // 「バージョン」列はこの値をそのまま表示し、target_image_tagへのopbase側フォールバックは
  // 行わない（04-REQUIREMENTS-CHANGE-enrichment-backfill-and-redmine-version.md参照）。
  redmine_version: string | null;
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

import InstanceList from "./InstanceList.svelte";

const sampleTargets: MockTarget[] = [
  {
    id: "target-1",
    host_id: "host-a",
    display_name: "Instance A",
    description: "本番環境",
    image: "redmine",
    target_image_tag: "5.1",
    redmine_version: "5.1.2",
    runtime_state: "running",
    service_state: "normal",
    started_at: "2026-08-20T02:05:00+09:00",
    product: "redmine",
    url: "https://redmine-a.example.com/redmine",
  },
  {
    id: "target-2",
    host_id: "host-b",
    display_name: "Instance B",
    description: null,
    image: "redmine",
    target_image_tag: "5.0",
    redmine_version: "5.0.1",
    runtime_state: "stopped",
    service_state: "abnormal",
    started_at: null,
    product: "redmica",
    url: "https://redmine-b.example.com/redmine",
  },
  {
    id: "target-3",
    host_id: "host-c",
    display_name: "Instance C",
    description: "検証環境",
    image: "redmine",
    target_image_tag: "5.1",
    redmine_version: "5.1.0",
    runtime_state: "unknown",
    service_state: "unknown",
    started_at: null,
    product: null,
    url: "https://redmine-c.example.com/redmine",
  },
];

describe("InstanceList", () => {
  it("OPB-REQ-F0503: targets storeの内容に応じて1行1インスタンスで描画される（全項目表示）", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    expect(rows).toHaveLength(3);

    const firstRow = within(rows[0]);
    expect(firstRow.getByText("host-a")).toBeInTheDocument();
    expect(firstRow.getByText("Instance A")).toBeInTheDocument();
    expect(firstRow.getByText("本番環境")).toBeInTheDocument();
    expect(firstRow.getByText("redmine")).toBeInTheDocument();
    // 「バージョン」列はredmine_versionを表示する（target_image_tagの"5.1"ではない。
    // 2026-09-02: "5.1"自体は新設の「ベースイメージ」列に表示されるようになったため、
    // 「行内のどこにも存在しない」ではなく「ベースイメージ列にのみ存在する」ことを検証する）
    expect(firstRow.getByText("5.1.2")).toBeInTheDocument();
    expect(firstRow.getByTestId("base-image-cell")).toHaveTextContent("5.1");

    const secondRow = within(rows[1]);
    expect(secondRow.getByText("host-b")).toBeInTheDocument();
    expect(secondRow.getByText("Instance B")).toBeInTheDocument();

    // 2026-09-01: `locality`廃止に伴い「所在」ラベルは表示されない（16-DESIGN-locality-removal.md参照）
    expect(screen.queryByText("同一ホスト")).not.toBeInTheDocument();
    expect(screen.queryByText("別ホスト")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0503: 列順がホスト・パス・ベースイメージ・バージョン・イメージ名・説明・サービス・コンテナ稼働・詳細の順になっている（ロゴはタイトル無し、表示名は見出し「インスタンス」で先頭2列。2026-08-26、イベントパネルとの表記統一。2026-09-01、`locality`廃止に伴い「所在」列を削除。2026-09-02、「ベースイメージ」列をパスとバージョンの間に追加）", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const headerCells = screen.getAllByRole("columnheader");
    const headerTexts = headerCells.map((c) => c.textContent?.trim() ?? "");

    // ロゴ列はタイトル無しの空セル、表示名列は「インスタンス」の見出しとして先頭2列に存在する
    expect(headerTexts[0]).toBe("");
    expect(headerTexts[1]).toBe("インスタンス");

    const expectedOrder = [
      "ホスト",
      "パス",
      "ベースイメージ",
      "バージョン",
      "イメージ名",
      "説明",
      "サービス",
      "コンテナ稼働",
      "詳細",
    ];
    const indices = expectedOrder.map((label) => headerTexts.indexOf(label));

    expect(indices).not.toContain(-1);
    for (let i = 1; i < indices.length; i += 1) {
      expect(indices[i]).toBeGreaterThan(indices[i - 1]);
    }

    // 2026-09-01: `locality`廃止に伴い「所在」列は存在しない（16-DESIGN-locality-removal.md参照）
    expect(headerTexts).not.toContain("所在");
  });

  it("OPB-REQ-F0503: パス列はurlのpath部分のみを表示する（ホスト名・ポートは含まない）", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    expect(within(rows[0]).getByTestId("path-cell")).toHaveTextContent("/redmine");
    expect(within(rows[0]).queryByText(/redmine-a\.example\.com/)).not.toBeInTheDocument();
  });

  it('OPB-REQ-F0503: イメージ名・バージョン・ベースイメージはenrichment未完了(null)の間' +
    '「確認中」と表示される（2026-09-02、ベースイメージ列追加に伴い3件へ更新）', () => {
    setMockTargets([
      {
        ...sampleTargets[0],
        id: "target-checking",
        image: null,
        target_image_tag: null,
        redmine_version: null,
      },
    ]);
    render(InstanceList);

    const row = screen.getAllByTestId("instance-row")[0];
    expect(within(row).getAllByText("確認中")).toHaveLength(3);
  });

  it('OPB-REQ-F0503, 2026-09-02追加: ベースイメージ列はtarget_image_tagの値を表示する', () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    expect(within(rows[0]).getByTestId("base-image-cell")).toHaveTextContent("5.1");
  });

  it("OPB-REQ-F0503: コンテナ稼働のラベルは正常/停止/不明の3値で表示される（色分けはnormal/abnormal/unknownを維持）", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    const runningState = within(rows[0]).getByTestId("runtime-state");
    expect(runningState).toHaveTextContent("正常");
    expect(runningState).toHaveAttribute("data-state", "normal");

    const stoppedState = within(rows[1]).getByTestId("runtime-state");
    expect(stoppedState).toHaveTextContent("停止");
    expect(stoppedState).toHaveAttribute("data-state", "abnormal");

    const unknownState = within(rows[2]).getByTestId("runtime-state");
    expect(unknownState).toHaveTextContent("不明");
    expect(unknownState).toHaveAttribute("data-state", "unknown");
  });

  it('OPB-REQ-F0601: runtime_state=="running"のときのみ起動日時(started_at)が「YYYY/MM/DD HH:MM ～」形式で併記される', () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    const runningStartedAt = within(rows[0]).getByTestId("started-at");
    expect(runningStartedAt.textContent?.trim()).toMatch(
      /^\d{4}\/\d{2}\/\d{2} \d{2}:\d{2} ～$/,
    );

    expect(within(rows[1]).queryByTestId("started-at")).not.toBeInTheDocument();
    expect(within(rows[2]).queryByTestId("started-at")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0506: コンテナ稼働がrunning/unknownのときは、service_stateの値をそのまま表示する", () => {
    setMockTargets([
      { ...sampleTargets[0], id: "s-abnormal", runtime_state: "running", service_state: "abnormal" },
      { ...sampleTargets[0], id: "s-unknown", runtime_state: "unknown", service_state: "unknown" },
      { ...sampleTargets[0], id: "s-normal", runtime_state: "running", service_state: "normal" },
    ]);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    const abnormal = within(rows[0]).getByTestId("service-state");
    expect(abnormal).toHaveTextContent("異常");
    expect(abnormal).toHaveAttribute("data-state", "abnormal");

    const unknown = within(rows[1]).getByTestId("service-state");
    expect(unknown).toHaveTextContent("不明");
    expect(unknown).toHaveAttribute("data-state", "unknown");

    const normal = within(rows[2]).getByTestId("service-state");
    expect(normal).toHaveTextContent("正常");
    expect(normal).toHaveAttribute("data-state", "normal");
  });

  it('OPB-REQ-F0503, F0506（2026-08-23追加）: コンテナ稼働が「停止」のときは、service_stateの値によらずサービス表示は「異常」になる', () => {
    setMockTargets([
      { ...sampleTargets[0], id: "stopped-normal", runtime_state: "stopped", service_state: "normal" },
      { ...sampleTargets[0], id: "stopped-abnormal", runtime_state: "stopped", service_state: "abnormal" },
      { ...sampleTargets[0], id: "stopped-unknown", runtime_state: "stopped", service_state: "unknown" },
    ]);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    rows.forEach((row) => {
      const serviceState = within(row).getByTestId("service-state");
      expect(serviceState).toHaveTextContent("異常");
      expect(serviceState).toHaveAttribute("data-state", "abnormal");
    });
  });

  it('OPB-REQ-F0503, F0506（2026-08-23追加）: コンテナ稼働が「不明」のときは上書きされない（service_stateをそのまま表示）', () => {
    setMockTargets([
      { ...sampleTargets[0], id: "unknown-normal", runtime_state: "unknown", service_state: "normal" },
      { ...sampleTargets[0], id: "unknown-abnormal", runtime_state: "unknown", service_state: "abnormal" },
    ]);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    expect(within(rows[0]).getByTestId("service-state")).toHaveTextContent("正常");
    expect(within(rows[1]).getByTestId("service-state")).toHaveTextContent("異常");
  });

  it("説明列は他の列よりも広い表示幅(min-width)を持つ", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const row = screen.getAllByTestId("instance-row")[0];
    const descriptionCell = within(row).getByTestId("description-cell");
    expect(descriptionCell.className).toMatch(/min-w-/);
  });

  it("ロゴはproductに応じて表示され、未確定・不明な場合はテキストのプレースホルダーが表示される", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    rows.forEach((row) => {
      expect(within(row).getByTestId("instance-logo")).toBeInTheDocument();
    });

    // sampleTargets[0]: product="redmine" -> 実画像(<img>)が表示される
    const redmineLogo = within(rows[0]).getByTestId("instance-logo");
    expect(redmineLogo.querySelector("img")).toBeInTheDocument();
    expect(redmineLogo.querySelector("img")?.getAttribute("src")).toMatch(/redmine-logo/);

    // sampleTargets[1]: product="redmica" -> 実画像(<img>)が表示される
    const redmicaLogo = within(rows[1]).getByTestId("instance-logo");
    expect(redmicaLogo.querySelector("img")).toBeInTheDocument();
    expect(redmicaLogo.querySelector("img")?.getAttribute("src")).toMatch(/redmica-logo/);

    // sampleTargets[2]: product=null -> 画像が無く、テキストプレースホルダーのまま
    const unknownLogo = within(rows[2]).getByTestId("instance-logo");
    expect(unknownLogo.querySelector("img")).not.toBeInTheDocument();
    expect(unknownLogo).toHaveTextContent("?");
  });

  it("ロゴが実画像のときは背景が白、テキストプレースホルダーのときは従来通りグレーになる", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");

    // sampleTargets[0]: product="redmine" -> 実画像。背景は白。
    expect(within(rows[0]).getByTestId("instance-logo").className).toMatch(/bg-white/);

    // sampleTargets[2]: product=null -> テキストプレースホルダー。背景は従来通りグレー。
    expect(within(rows[2]).getByTestId("instance-logo").className).toMatch(/bg-gray-700/);
  });

  it("OPB-REQ-F0503: ロゴをクリックすると対象インスタンスのurlが新しいタブで開かれる", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    setMockTargets(sampleTargets);
    render(InstanceList);

    const firstRow = screen.getAllByTestId("instance-row")[0];
    const logo = within(firstRow).getByTestId("instance-logo");
    await fireEvent.click(logo);

    expect(openSpy).toHaveBeenCalledWith(sampleTargets[0].url, "_blank");
    openSpy.mockRestore();
  });

  it("独立スクロール領域(overflow-y-auto)を持つ", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const scrollContainer = screen.getByTestId("instance-list-scroll");
    expect(scrollContainer.className).toMatch(/overflow-y-auto/);
  });

  it("OPB-REQ-F0504: 各行に「詳細」ボタンを持つ", () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    expect(rows).toHaveLength(3);

    rows.forEach((row) => {
      expect(within(row).getByRole("button", { name: "詳細" })).toBeInTheDocument();
    });
  });

  it("OPB-REQ-F0504: 「詳細」ボタン押下でcurrentViewが\"instanceDetail\"になり、selectedTargetへ対象IDが設定される（フルページ遷移ではなくSPA内切り替え）", async () => {
    setMockTargets(sampleTargets);
    render(InstanceList);

    const rows = screen.getAllByTestId("instance-row");
    await fireEvent.click(within(rows[1]).getByRole("button", { name: "詳細" }));

    expect(get(currentView)).toBe("instanceDetail");
    expect(get(selectedTarget)).toBe(sampleTargets[1].id);
  });

  it("登録インスタンスが0件の場合は行が描画されない", () => {
    setMockTargets([]);
    render(InstanceList);

    expect(screen.queryAllByTestId("instance-row")).toHaveLength(0);
  });

  it("OPB-REQ-F0510: hostプロップを指定すると該当host_idのインスタンスのみ表示する", () => {
    setMockTargets(sampleTargets);
    render(InstanceList, { host: "host-b" });

    const rows = screen.getAllByTestId("instance-row");
    expect(rows).toHaveLength(1);
    expect(within(rows[0]).getByText("Instance B")).toBeInTheDocument();
  });

  it("OPB-REQ-F0510: hostプロップが未指定（既定null）の場合は全件表示する（回帰確認）", () => {
    setMockTargets(sampleTargets);
    render(InstanceList, { host: null });

    expect(screen.getAllByTestId("instance-row")).toHaveLength(3);
  });
});
