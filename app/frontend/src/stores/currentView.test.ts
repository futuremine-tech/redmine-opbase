// currentView ストアの単体テスト
// 対応要件: OPB-REQ-F0701
//
// currentView.ts の想定する公開API（STEP4実装の仕様、15-DESIGN-instance-provisioning.md
// 「責務分割（frontend）」参照。hostSelection.tsと同型の軽量view-stateストア。
// "instanceDetail"は1E-DESIGN-instance-detail-display.mdで追加）:
//   - `currentView`: writable<"home" | "instanceCreate" | "instanceDetail">、既定値"home"
//   - SPAルータは導入せず、App.svelteの<main>が`$currentView`の値に応じて
//     {#if}/{:else if}分岐でHome/InstanceCreate/InstanceDetailを切り替える想定

import { describe, expect, it } from "vitest";
import { get } from "svelte/store";
import { currentView } from "./currentView";

describe("stores/currentView", () => {
  it("OPB-REQ-F0701: 既定値は\"home\"である", () => {
    expect(get(currentView)).toBe("home");
  });

  it("OPB-REQ-F0701: set(\"instanceCreate\")で値が更新される", () => {
    currentView.set("instanceCreate");
    expect(get(currentView)).toBe("instanceCreate");

    currentView.set("home");
  });

  it("OPB-REQ-F0504: set(\"instanceDetail\")で値が更新される", () => {
    currentView.set("instanceDetail");
    expect(get(currentView)).toBe("instanceDetail");

    currentView.set("home");
  });
});
