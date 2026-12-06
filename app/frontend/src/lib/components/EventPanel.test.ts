// EventPanel の単体テスト
// 対応要件: OPB-REQ-F0512, F0513, F0514, F0521
//
// EventPanel.svelte の想定する仕様（STEP4実装の仕様。14-DESIGN-event-monitoring.md
// 「イベント監視パネルの表示・ソート・フィルタ・自動更新」「イベント種別・重要度の共通スキーマ」、
// 20-DESIGN-INTERNAL.md「内部設計（追加5）」EventPanel.svelte節を踏まえ、STEP3のテスト作成
// 時点で確定した詳細仕様）:
//   - `export let host: string | null = null;`（OPB-REQ-F0521）。
//   - ルート要素は`data-testid="event-panel"`を持ち、`data-host`属性へ現在の`host`の値
//     （nullの場合は空文字列）を反映する（Home.svelte側からの合成テストのための目印。
//     InstanceList.svelteのdata-testid規約に倣う）。
//   - `../../stores/events`の`events`ストアを購読し、発生日時・種別・インスタンス・
//     重要度・イベント内容の5列テーブルで描画する（OPB-REQ-F0512。2026-08-26、ユーザー指示に
//     より列順を「発生日時・発生インスタンス・イベント種別・重要度・イベント内容」から変更、
//     さらに列見出し「種別」「インスタンス」をフィルタのラベルと統一するよう変更）。
//     列見出しはこの順。各行は`data-testid="event-row"`。セルは`data-testid="occurred-at-cell"` /
//     `"instance-cell"` / `"type-cell"` / `"severity-cell"` / `"message-cell"`。
//   - `occurred-at-cell`は`event.occurred_at`（ISO8601、UTC）をJST（Asia/Tokyo）へ変換し
//     `YYYY/MM/DD HH:MM:SS`形式（24時間表記、ゼロ埋め）で表示する（2026-08-26追加、
//     ユーザー指摘: ISO表記のままでは読みにくい）。
//   - イベント種別（`event_type`）は下表に従い日本語ラベルへ変換して`type-cell`に表示する
//     （OPB-REQ-F0514、14-DESIGN「イベント種別・重要度の共通スキーマ」節）。
//   - `severity`は日本語ラベル変換は行わず、値（info/warning/critical）をそのまま
//     `severity-cell`に表示する。ただし重要度に応じて`severity-cell`の文字色を変える
//     （`critical`="text-red-400"、`warning`="text-yellow-400"、`info`="text-white"、
//     2026-08-24追加。`InstanceList.svelte`と同じTailwindクラスによる色分け慣習）。
//   - フィルタ: `data-testid="filter-type"` / `"filter-instance"` / `"filter-severity"`の
//     3つの`<select>`要素を、この表示順（種別・インスタンス・重要度、2026-08-26ユーザー指示
//     により「種別・重要度・インスタンス」から変更）で持つ（AND条件、OPB-REQ-F0513）。
//     `filter-instance`の選択肢は、
//     現在`$events`に含まれる`instance_key`のユニーク値から構成する（値=instance_key、
//     ラベル=instance_display_name。本設計時点でインスタンス一覧の取得元がtargetsストア
//     経由かevents自身の内容からの導出か明記されていないため、追加のストア依存を増やさない
//     evetns自身からの導出を採用した）。いずれの`<select>`も変更時、選択値を対応するparam
//     （type/severity/instance）として`../../stores/events`の`fetchEvents`を呼ぶ。値を
//     未選択（空文字列）に戻した場合は該当paramを付けずに呼ぶ。
//   - 発生日時列ヘッダには`data-testid="sort-occurred-at"`のクリック可能要素を持つ。クリックの
//     たびに`order`パラメータ（"asc"/"desc"）を反転させて`fetchEvents`を呼ぶ。既定は
//     発生日時の新しい順（`order="desc"`、14-DESIGN）のため、初回クリックで`order:"asc"`、
//     2回目のクリックで`order:"desc"`に戻る。
//   - マウント時、現在のフィルタ・ソート・`host`から組み立てたparamsで`fetchEvents`を呼び、
//     以後`../../stores/events`の`startPolling`によるポーリングに委ねる
//     （`stores/events.ts`側がフィルタ変更後の条件維持ポーリングを担当するため、EventPanel
//     自身はポーリングのインターバル管理は行わない）。
//   - `host`はリアクティブなプロップである（OPB-REQ-F0521、2026-08-24追加）。マウント後に
//     `host`の値が変化した場合（サイドメニューでのHome⇄特定ホストの切り替え、Home.svelte自体は
//     再マウントされず`$hostSelection`の値変化として伝播するため）、その時点のフィルタ・ソートを
//     保持したまま新しい`host`を含むparamsで`fetchEvents`を即座に呼び直す。onMount時の1回だけで
//     なく、`host`の変化を監視するリアクティブな仕組み（`$:`）で実現すること。

import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/svelte";
import { tick } from "svelte";

interface MockEvent {
  id: number;
  occurred_at: string;
  host_id: string | null;
  instance_key: string | null;
  instance_display_name: string | null;
  event_type:
    | "system_log"
    | "redmine_log"
    | "auth"
    | "resource_threshold"
    | "container"
    | "process"
    | "job"
    | "monitoring_error";
  severity: "info" | "warning" | "critical";
  message: string;
  detail: string | null;
}

const { mockEventsStore, setMockEvents } = vi.hoisted(() => {
  let value: MockEvent[] = [];
  let listeners: Array<(v: MockEvent[]) => void> = [];
  const store = {
    subscribe(fn: (v: MockEvent[]) => void) {
      fn(value);
      listeners.push(fn);
      return () => {
        listeners = listeners.filter((l) => l !== fn);
      };
    },
  };
  const setMockEvents = (v: MockEvent[]) => {
    value = v;
    listeners.forEach((fn) => fn(value));
  };
  return { mockEventsStore: store, setMockEvents };
});

vi.mock("../../stores/events", () => ({
  events: mockEventsStore,
  fetchEvents: vi.fn(),
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

import EventPanel from "./EventPanel.svelte";
import { fetchEvents } from "../../stores/events";

const sampleEvents: MockEvent[] = [
  {
    id: 1,
    occurred_at: "2026-08-25T09:00:00+09:00",
    host_id: "host-a",
    instance_key: "target-1",
    instance_display_name: "Instance A",
    event_type: "container",
    severity: "critical",
    message: "コンテナが停止しました",
    detail: null,
  },
  {
    id: 2,
    occurred_at: "2026-08-25T08:00:00+09:00",
    host_id: "host-a",
    instance_key: "target-2",
    instance_display_name: "Instance B",
    event_type: "resource_threshold",
    severity: "warning",
    message: "CPU使用率が95%を超過しました",
    detail: null,
  },
];

const allEventTypes: Array<{ type: MockEvent["event_type"]; label: string }> = [
  { type: "system_log", label: "システムログ" },
  { type: "redmine_log", label: "Redmineログ" },
  { type: "auth", label: "認証警告" },
  { type: "resource_threshold", label: "リソース警告" },
  { type: "container", label: "コンテナ異常" },
  { type: "process", label: "プロセス異常" },
  { type: "job", label: "ジョブ実行" },
  { type: "monitoring_error", label: "監視異常" },
];

beforeEach(() => {
  vi.mocked(fetchEvents).mockClear();
  setMockEvents([]);
});

describe("EventPanel", () => {
  it("OPB-REQ-F0512: 発生日時がJST・YYYY/MM/DD HH:MM:SS形式で表示される（2026-08-26追加）", () => {
    const events: MockEvent[] = [
      { ...sampleEvents[0], id: 1, instance_key: "target-1", occurred_at: "2026-08-25T14:59:48.988990+00:00" },
    ];
    setMockEvents(events);
    render(EventPanel, { host: null });

    const rows = screen.getAllByTestId("event-row");
    // UTC 14:59:48 -> JST(+9) 23:59:48
    expect(within(rows[0]).getByTestId("occurred-at-cell")).toHaveTextContent("2026/08/25 23:59:48");
  });

  it("OPB-REQ-F0512: イベント一覧が5列（発生日時・種別・インスタンス・重要度・イベント内容）で描画される", () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });

    const headerCells = screen.getAllByRole("columnheader");
    const headerTexts = headerCells.map((c) => c.textContent?.trim() ?? "");
    expect(headerTexts).toEqual(
      expect.arrayContaining(["発生日時", "インスタンス", "種別", "重要度", "イベント内容"]),
    );

    const rows = screen.getAllByTestId("event-row");
    expect(rows).toHaveLength(2);

    const firstRow = within(rows[0]);
    expect(firstRow.getByTestId("occurred-at-cell")).not.toBeEmptyDOMElement();
    expect(firstRow.getByTestId("instance-cell")).toHaveTextContent("Instance A");
    expect(firstRow.getByTestId("type-cell")).toHaveTextContent("コンテナ異常");
    expect(firstRow.getByTestId("severity-cell")).toHaveTextContent("critical");
    expect(firstRow.getByTestId("message-cell")).toHaveTextContent("コンテナが停止しました");
  });

  it("OPB-REQ-F0514: event_type内部値が日本語表示ラベルへ変換される（8種別すべて）", () => {
    const events: MockEvent[] = allEventTypes.map(({ type }, i) => ({
      ...sampleEvents[0],
      id: i + 1,
      instance_key: `target-${i}`,
      event_type: type,
    }));
    setMockEvents(events);
    render(EventPanel, { host: null });

    const rows = screen.getAllByTestId("event-row");
    expect(rows).toHaveLength(allEventTypes.length);

    rows.forEach((row, i) => {
      expect(within(row).getByTestId("type-cell")).toHaveTextContent(allEventTypes[i].label);
      // 内部値がそのまま表示されていないことも確認する
      expect(within(row).getByTestId("type-cell")).not.toHaveTextContent(allEventTypes[i].type);
    });
  });

  it("OPB-REQ-F0513: 種別フィルタ(<select>)を変更するとtypeパラメータ付きでfetchEventsが呼ばれる", async () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });
    vi.mocked(fetchEvents).mockClear();

    await fireEvent.change(screen.getByTestId("filter-type"), {
      target: { value: "container" },
    });

    expect(fetchEvents).toHaveBeenCalledWith(expect.objectContaining({ type: "container" }));
  });

  it("OPB-REQ-F0513: 重要度フィルタ(<select>)を変更するとseverityパラメータ付きでfetchEventsが呼ばれる", async () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });
    vi.mocked(fetchEvents).mockClear();

    await fireEvent.change(screen.getByTestId("filter-severity"), {
      target: { value: "critical" },
    });

    expect(fetchEvents).toHaveBeenCalledWith(expect.objectContaining({ severity: "critical" }));
  });

  it("OPB-REQ-F0513: インスタンスフィルタ(<select>)を変更するとinstanceパラメータ付きでfetchEventsが呼ばれる", async () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });
    vi.mocked(fetchEvents).mockClear();

    const instanceFilter = screen.getByTestId("filter-instance");
    expect(within(instanceFilter).getByRole("option", { name: "Instance A" })).toBeInTheDocument();

    await fireEvent.change(instanceFilter, { target: { value: "target-1" } });

    expect(fetchEvents).toHaveBeenCalledWith(expect.objectContaining({ instance: "target-1" }));
  });

  it("OPB-REQ-F0513: 発生日時列ヘッダクリックでソート順(order)が反転する", async () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });
    vi.mocked(fetchEvents).mockClear();

    const sortHeader = screen.getByTestId("sort-occurred-at");

    await fireEvent.click(sortHeader);
    expect(fetchEvents).toHaveBeenLastCalledWith(expect.objectContaining({ order: "asc" }));

    await fireEvent.click(sortHeader);
    expect(fetchEvents).toHaveBeenLastCalledWith(expect.objectContaining({ order: "desc" }));
  });

  it("OPB-REQ-F0521: hostプロップがfetchEventsのクエリへ反映される", () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: "host-a" });

    expect(fetchEvents).toHaveBeenCalledWith(expect.objectContaining({ host: "host-a" }));
  });

  it("OPB-REQ-F0521: hostプロップが未指定（既定null）の場合、fetchEventsのクエリにhostが含まれない（回帰確認）", () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: null });

    const calls = vi.mocked(fetchEvents).mock.calls;
    expect(calls.length).toBeGreaterThan(0);
    calls.forEach(([params]) => {
      expect(params?.host).toBeFalsy();
    });
  });

  it("OPB-REQ-F0521: ルート要素がdata-host属性へhostの値を反映する", () => {
    setMockEvents(sampleEvents);
    render(EventPanel, { host: "host-a" });

    expect(screen.getByTestId("event-panel")).toHaveAttribute("data-host", "host-a");
  });

  it("OPB-REQ-F0521: マウント後にhostプロップが変化すると、新しいhostでfetchEventsが再度呼ばれる（2026-08-24追加）", async () => {
    setMockEvents(sampleEvents);
    const { rerender } = render(EventPanel, { host: null });
    vi.mocked(fetchEvents).mockClear();

    await rerender({ host: "host-a" });
    await tick();

    expect(fetchEvents).toHaveBeenCalledWith(expect.objectContaining({ host: "host-a" }));
  });

  it("OPB-REQ-F0521: hostがnullへ戻ると、hostパラメータを含まないfetchEventsが再度呼ばれる（2026-08-24追加）", async () => {
    setMockEvents(sampleEvents);
    const { rerender } = render(EventPanel, { host: "host-a" });
    vi.mocked(fetchEvents).mockClear();

    await rerender({ host: null });
    await tick();

    const calls = vi.mocked(fetchEvents).mock.calls;
    expect(calls.length).toBeGreaterThan(0);
    calls.forEach(([params]) => {
      expect(params?.host).toBeFalsy();
    });
  });

  it("OPB-REQ-F0521: hostプロップ変化後もdata-host属性が更新される（2026-08-24追加）", async () => {
    setMockEvents(sampleEvents);
    const { rerender } = render(EventPanel, { host: null });

    await rerender({ host: "host-b" });
    await tick();

    expect(screen.getByTestId("event-panel")).toHaveAttribute("data-host", "host-b");
  });

  it("OPB-REQ-F0515: 重要度に応じてseverity-cellの文字色クラスが変わる（critical=赤/warning=黄/info=白）", () => {
    const events: MockEvent[] = [
      { ...sampleEvents[0], id: 1, instance_key: "target-1", severity: "critical" },
      { ...sampleEvents[0], id: 2, instance_key: "target-2", severity: "warning" },
      { ...sampleEvents[0], id: 3, instance_key: "target-3", severity: "info" },
    ];
    setMockEvents(events);
    render(EventPanel, { host: null });

    const rows = screen.getAllByTestId("event-row");
    expect(within(rows[0]).getByTestId("severity-cell")).toHaveClass("text-red-400");
    expect(within(rows[1]).getByTestId("severity-cell")).toHaveClass("text-yellow-400");
    expect(within(rows[2]).getByTestId("severity-cell")).toHaveClass("text-white");
  });

  it("登録イベントが0件の場合は行が描画されない", () => {
    setMockEvents([]);
    render(EventPanel, { host: null });

    expect(screen.queryAllByTestId("event-row")).toHaveLength(0);
  });
});
