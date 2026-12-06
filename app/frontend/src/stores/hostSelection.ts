// hostSelection.ts: サイドメニューで選択中のホストIDを保持する
// 対応要件: OPB-REQ-F0508〜F0511
//
// SPAルータは導入せず（構成のミニマルさを優先、13-DESIGN-host-selection-and-metrics.md参照）、
// 軽量なwritableストアで選択状態のみを管理する。既定null（未選択=Home相当）。

import { writable } from "svelte/store";

export const hostSelection = writable<string | null>(null);
