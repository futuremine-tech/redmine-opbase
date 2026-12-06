// currentView.ts: サイドメニューでの画面切り替え状態を保持する
// 対応要件: OPB-REQ-F0701
//
// hostSelection.tsと同じ軽量view-stateストア。SPAルータは導入せず、App.svelteの<main>が
// この値に応じて{#if}/{:else if}分岐でHome/InstanceCreate/InstanceDetailを切り替える。
//
// "instanceDetail"（1E-DESIGN-instance-detail-display.md参照、OPB-REQ-F0504）: 対象
// インスタンスIDはこのストアでは持たず、`selectedTarget.ts`で別管理する（hostSelection.ts
// と同じ「view状態」と「対象の識別子」を分離する既存方針を踏襲）。

import { writable } from "svelte/store";

export const currentView = writable<"home" | "instanceCreate" | "instanceDetail">("home");
