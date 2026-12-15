// backgroundOperations.ts: GET /api/operations/status への常駐ポーリングと
// インスタンス作成関連の操作API呼び出し
// 対応要件: OPB-REQ-F0701〜F0709
//
// targets.ts/events.ts と異なり、コンポーネントのonMount/onDestroyには紐づけない
// （App.svelteのrestoreSession成功後に一度だけstartPollingし、ログアウトまで継続する）。
// 旧称stores/provisioning.ts（design_log.md 2026-08-29 17:30エントリ参照。将来
// バックアップ・定期ジョブ管理等の機能が追加された場合もこの1つのポーリングへ相乗りできる
// よう、GET /api/operations/status の生レスポンスをそのまま保持する`operations`と、
// そこから`data.provisioning`を取り出す派生storeという2段構成にしている）。

import { derived, writable } from "svelte/store";
import { basePath, notifySessionExpired } from "./session";
import { currentView } from "./currentView";

export interface ProvisioningStep {
  name: string;
  state: "done" | "in_progress" | "pending" | "failed";
}

export interface ProvisioningState {
  status: "idle" | "running" | "succeeded" | "failed" | "cancelled";
  steps?: ProvisioningStep[];
  message?: string | null;
  detail?: string | null; // OPB-REQ-F0708「詳細を見る」用の技術的出力
  // OPB-REQ-F0704改訂（#20）: 公開設定に関する警告（F0712の手作業案内、F0713の失敗）が
  // 伴う場合は真。利用者が「OK」を選択するまで自動disrmissしない判定に使う。
  publish_warning?: boolean;
  // 作成条件・開始時刻（2026-09-01追加、OPB-REQ-F0704。進捗画面に確認ダイアログと
  // 同じ作成条件・経過時間を表示するため。idle状態では含まれない）。
  display_name?: string;
  host_id?: string;
  product?: string;
  base_image?: string;
  relative_url_root?: string;
  started_at?: string;
  result?: {
    display_name: string;
    host_id: string;
    product: string;
    version: string;
    url: string;
  };
}

// プラグインの反映（1G-DESIGN-plugin-management.md 7.3節・8節）。
// 対応要件: OPB-REQ-F0811〜F0820
export interface PluginReservation {
  kind: "add" | "update" | "delete";
  name: string;
  url: string | null;
  ref: string | null;
}

export interface PluginReflectStep {
  name: string;
  state: "done" | "in_progress" | "pending" | "failed";
  rollback: boolean; // 失敗・中止後の復元のステップか
}

export interface PluginReflectState {
  status: "idle" | "running" | "succeeded" | "failed" | "cancelled";
  target_id?: string;
  display_name?: string;
  host_id?: string;
  reservations?: PluginReservation[];
  steps?: PluginReflectStep[];
  message?: string | null;
  detail?: string | null;
  was_running?: boolean;
  restored?: boolean;
  started_at?: string;
}

export interface OperationsStatus {
  provisioning?: ProvisioningState;
  plugin_reflect?: PluginReflectState;
  [key: string]: unknown;
}

export interface CreateInstanceInput {
  host_id: string;
  product: string;
  base_image: string;
  relative_url_root: string;
  include_solidqueue_plugin: boolean;
  display_name: string;
  description: string | null;
}

export const operations = writable<OperationsStatus>({});

// 「OK」押下（acknowledgeCompletion）はサーバーへの問い合わせを行わないため、backendの
// ジョブは`succeeded`のまま残り続ける（`start()`の多重実行防止は`status==="running"`のみを
// 見ており、`succeeded`はブロックしない——次の`start()`が新しいジョブで上書きするまで、
// ポーリングは同じ完了結果を返し続ける）。そのため、単純に`operations`へ`idle`を書き戻すだけ
// では次のポーリング周期（既定5秒後）で`succeeded`へ巻き戻ってしまう。ここではdismiss済みか
// どうかをこのモジュール内に保持し、rawのstatusが`succeeded`以外へ変わった時点（＝新しい
// ジョブの開始、またはbackend側の状態変化）で自動的にリセットする。
//
// OPB-REQ-F0704: 完了の瞬間に新規作成画面（currentView==="instanceCreate"）を表示して
// いなかった場合はdismiss済み扱いとし、succeeded画面を経由せず直ちにidleを返す。また、
// 表示中に完了しsucceeded画面が出た後でも、「OK」を押さず他画面へ遷移した場合は同様に
// dismiss済みとする（15-DESIGN-instance-provisioning.md 正常シナリオ#5参照）。
// このため`provisioning`は`operations`だけでなく`currentView`にも依存する。
let succeededDismissed = false;

export const provisioning = derived<[typeof operations, typeof currentView], ProvisioningState>(
  [operations, currentView],
  ([$operations, $currentView]) => {
    const current = $operations.provisioning ?? { status: "idle" };
    if (current.status !== "succeeded") {
      succeededDismissed = false;
      return current;
    }
    // OPB-REQ-F0704改訂（#20）: 公開設定に関する警告が伴う場合は、利用者がOKを選択する
    // （acknowledgeCompletion()を呼ぶ）までは自動dismissしない。
    if (!succeededDismissed && $currentView !== "instanceCreate" && !current.publish_warning) {
      succeededDismissed = true;
    }
    return succeededDismissed ? { status: "idle" } : current;
  },
);

let intervalId: ReturnType<typeof setInterval> | undefined;

/** GET /api/operations/status を1回だけ即座に呼びoperationsストアを更新する。
 * start()成功直後に、次の定期ポーリング（既定5秒間隔）を待たずに進捗表示へ反映させるために
 * 公開する（2026-09-01追加、15-DESIGN-instance-provisioning.md参照）。 */
export async function fetchOperations(): Promise<void> {
  const response = await fetch(`${basePath()}/api/operations/status`, {
    credentials: "include",
  });
  if (!response.ok) {
    if (response.status === 401) {
      notifySessionExpired(); // OPB-REQ-F0409
    }
    return;
  }
  const body = (await response.json()) as OperationsStatus;
  operations.set(body);
}

/** 呼び出し直後に1回取得し、以後intervalMs間隔でポーリングする */
export function startPolling(intervalMs: number = 5000): void {
  stopPolling();
  void fetchOperations();
  intervalId = setInterval(() => {
    void fetchOperations();
  }, intervalMs);
}

export function stopPolling(): void {
  if (intervalId !== undefined) {
    clearInterval(intervalId);
    intervalId = undefined;
  }
}

async function postJson(path: string, body?: unknown): Promise<Record<string, unknown>> {
  const response = await fetch(`${basePath()}${path}`, {
    method: "POST",
    credentials: "include",
    ...(body !== undefined
      ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : {}),
  });
  return (await response.json()) as Record<string, unknown>;
}

export function start(formInput: CreateInstanceInput): Promise<Record<string, unknown>> {
  return postJson("/api/provisioning/start", formInput);
}

export function cancel(): Promise<Record<string, unknown>> {
  return postJson("/api/provisioning/cancel");
}

export function discard(): Promise<Record<string, unknown>> {
  return postJson("/api/provisioning/discard");
}

export function keep(): Promise<Record<string, unknown>> {
  return postJson("/api/provisioning/keep");
}

/** 「OK」押下時、ローカルの表示状態をidle相当へリセットする（サーバーへの問い合わせは行わない） */
export function acknowledgeCompletion(): void {
  succeededDismissed = true;
  // operationsの中身自体は変更しない（生レスポンスをそのまま保持する設計を崩さない）。
  // 新しいオブジェクト参照でのupdateにより、derivedのprovisioningを即座に再計算させる
  // （呼び出さないと次のポーリング周期までUIの表示切替が遅れてしまう）。
  operations.update((current) => ({ ...current }));
}

/** GET /api/operations/status の`plugin_reflect`（無ければidle）。新規作成と異なり、表示の確認は
 * backendへ伝える（acknowledgePluginReflect）ため、ローカルの表示状態は持たない */
export const pluginReflect = derived<typeof operations, PluginReflectState>(
  operations,
  ($operations) => $operations.plugin_reflect ?? { status: "idle" },
);

/** 反映の中止（POST /api/plugin-reflect/cancel） */
export function cancelPluginReflect(): Promise<Record<string, unknown>> {
  return postJson("/api/plugin-reflect/cancel");
}

/** 反映の結果の確認（POST /api/plugin-reflect/acknowledge の後、状態を取り直す） */
export async function acknowledgePluginReflect(): Promise<void> {
  await postJson("/api/plugin-reflect/acknowledge");
  await fetchOperations();
}
