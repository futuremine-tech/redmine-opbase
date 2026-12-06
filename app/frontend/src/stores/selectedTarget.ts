// selectedTarget.ts: インスタンス詳細画面（currentView==="instanceDetail"）が対象とする
// インスタンスIDを保持する
// 対応要件: OPB-REQ-F0504
//
// hostSelection.tsと同じ軽量ストア。既定null（詳細画面を表示していない間は未使用）。
// 1E-DESIGN-instance-detail-display.md「5.1 画面遷移」参照。

import { writable } from "svelte/store";

export const selectedTarget = writable<string | null>(null);
