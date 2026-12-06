// Home の単体テスト
// 対応要件: OPB-REQ-F0403, OPB-REQ-F0509〜F0511, OPB-REQ-F0512〜F0521（イベント監視パネル追加分）
//
// Home.svelte（拡張、OPB-REQ-F0509〜F0511）の想定する仕様（STEP4実装の仕様）:
//   - `../stores/hostSelection`の`hostSelection`ストアを購読する
//   - `hostSelection`が非nullのとき、iframe srcへ`&var-host={host}`を付加する（F0509）
//   - `hostSelection`がnullのとき、iframe srcにvar-hostパラメータを含めない（F0511、既存の挙動）
//   - `InstanceList`へ`host`プロップとして`hostSelection`の現在値をそのまま渡す（F0510）
//   - 選択中の視認性（2026-08-23追加、実機確認でのユーザー指摘）: `hostSelection`が非nullの
//     とき、`data-testid="selected-host-label"`を持つ要素にホスト名をテキストとして表示する。
//     nullのときはこの要素自体を描画しない（既存のHome表示を変更しない）
//   - イベント監視パネル追加（14-DESIGN-event-monitoring.md「イベント監視パネルの表示・ソート・
//     フィルタ・自動更新」、20-DESIGN-INTERNAL.md「内部設計（追加5）」）: 既存の
//     `<InstanceList host={$hostSelection} />`の下に`<EventPanel host={$hostSelection} />`を
//     追加し、同じ`host`値を渡す（F0521）。`EventPanel`のルート要素は
//     `data-testid="event-panel"`・`data-host`属性を持つ（EventPanel.test.tsの仕様と共通）。
import { render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../stores/session", () => ({
  basePath: () => "/opbase",
}));

interface MockTarget {
  id: string;
  host_id: string;
  display_name: string;
  description: string | null;
  image: string | null;
  target_image_tag: string | null;
  redmine_version: string | null;
  runtime_state: "running" | "stopped" | "unknown";
  service_state: "normal" | "abnormal" | "unknown";
  started_at: string | null;
  product: "redmine" | "redmica" | null;
  url: string;
}

function makeTarget(overrides: Partial<MockTarget> & Pick<MockTarget, "id" | "host_id" | "display_name">): MockTarget {
  return {
    description: null,
    image: "redmine",
    target_image_tag: "5.1",
    redmine_version: "5.1.2",
    runtime_state: "running",
    service_state: "normal",
    started_at: "2026-08-20T02:05:00+09:00",
    product: "redmine",
    url: "https://example.com/redmine",
    ...overrides,
  };
}

const { mockTargetsStore, setMockTargets } = vi.hoisted(() => {
  let value: unknown[] = [];
  let listeners: Array<(v: unknown[]) => void> = [];
  const store = {
    subscribe(fn: (v: unknown[]) => void) {
      fn(value);
      listeners.push(fn);
      return () => {
        listeners = listeners.filter((l) => l !== fn);
      };
    },
  };
  const setMockTargets = (v: unknown[]) => {
    value = v;
    listeners.forEach((fn) => fn(value));
  };
  return { mockTargetsStore: store, setMockTargets };
});

// Home.svelte はマウント時に targets ストアのポーリングを開始する（OPB-REQ-F0503）。
// このテストはiframe src生成・InstanceListへの絞り込み反映を検証対象とするため、
// 実fetchを発生させないようモックする。
vi.mock("../stores/targets", () => ({
  targets: mockTargetsStore,
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

// EventPanel（未実装、STEP4）がマウントされると`../stores/events`のfetchEvents/startPolling
// を呼ぶ想定のため、他ストア同様に実fetchを発生させないようモックしておく
// （EventPanel.test.tsの仕様コメント参照）。
vi.mock("../stores/events", () => ({
  events: { subscribe: () => () => {} },
  fetchEvents: vi.fn(),
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
}));

import Home from "./Home.svelte";
import { hostSelection } from "../stores/hostSelection";

afterEach(() => {
  hostSelection.set(null);
  setMockTargets([]);
});

describe("Home", () => {
  it("OPB-REQ-F0403: window.__OPBASE_BASE__を反映したiframe srcが生成される", () => {
    render(Home);
    const iframe = screen.getByTitle("host-metrics-dashboard") as HTMLIFrameElement;
    expect(iframe.src).toContain("/opbase/grafana/");
  });

  it("OPB-REQ-F0511: hostSelectionがnullのときiframe srcにvar-hostが含まれない（既存挙動）", () => {
    hostSelection.set(null);
    render(Home);
    const iframe = screen.getByTitle("host-metrics-dashboard") as HTMLIFrameElement;
    expect(iframe.src).not.toContain("var-host");
  });

  it("OPB-REQ-F0509: hostSelectionが設定されているときiframe srcへ&var-host={host}が付加される", () => {
    hostSelection.set("host-a");
    render(Home);
    const iframe = screen.getByTitle("host-metrics-dashboard") as HTMLIFrameElement;
    expect(iframe.src).toContain("var-host=host-a");
  });

  it("OPB-REQ-F0510: hostSelectionが設定されている場合、InstanceListが該当ホストのみへ絞り込まれる", () => {
    setMockTargets([
      makeTarget({ id: "t1", host_id: "host-a", display_name: "Instance A" }),
      makeTarget({ id: "t2", host_id: "host-b", display_name: "Instance B" }),
    ]);
    hostSelection.set("host-a");
    render(Home);

    expect(screen.getByText("Instance A")).toBeInTheDocument();
    expect(screen.queryByText("Instance B")).not.toBeInTheDocument();
  });

  it("hostSelectionが設定されているとき、選択中ホスト名のラベルが表示される", () => {
    hostSelection.set("host-a");
    render(Home);

    expect(screen.getByTestId("selected-host-label")).toHaveTextContent("host-a");
  });

  it("hostSelectionがnullのとき、選択中ホスト名のラベルは表示されない（既存表示を維持）", () => {
    hostSelection.set(null);
    render(Home);

    expect(screen.queryByTestId("selected-host-label")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0521: EventPanelがInstanceListの下にマウントされ、同じhost値を受け取る", () => {
    hostSelection.set("host-a");
    render(Home);

    const instanceListScroll = screen.getByTestId("instance-list-scroll");
    const eventPanel = screen.getByTestId("event-panel");

    // EventPanelがInstanceListより後（DOM順で後続）に配置されている
    expect(
      instanceListScroll.compareDocumentPosition(eventPanel) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // InstanceListと同じhost値（hostSelectionの現在値）を受け取っている
    expect(eventPanel).toHaveAttribute("data-host", "host-a");
  });
});
