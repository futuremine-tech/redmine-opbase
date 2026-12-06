<script lang="ts">
  // InstanceCreateProgress.svelte: 進捗表示・完了・失敗/中止の各状態を出し分ける
  // 対応要件: OPB-REQ-F0703〜F0708
  //
  // ステップ一覧はprovisioning.stepsをそのまま描画する（プラグイン含める指定時は8件、
  // 含めない指定時は7件——add-pluginを含まない——という違いはbackend側
  // （provisioning_status_result/map_to_progress_steps）が既に確定させている前提で、
  // 本コンポーネント自身はステップ数の判定を行わない）。
  //
  // onCancel/onKeep/onDiscard/onAcknowledgeはコールバックprops（2026-08-29修正: 当初on:cancel等の
  // カスタムイベント+component.$on()で検証する設計だったが、Svelte 5では
  // component.$on()が廃止されており動作しないことがVersionTagCombobox.svelteの動作確認時に
  // 判明したため変更した）。
  //
  // 失敗/中止済み状態の操作再設計（2026-09-04、18-DESIGN-provisioning-failure-recovery.md
  // 参照）: 旧「クリア」1ボタンを「詳細を見る」（detailが真値の場合のみ表示、開閉トグル）・
  // 「維持して終了」（onKeep、即実行）・「破棄して終了」（onDiscard、確認ダイアログを
  // 経由してから実行）の構成へ再設計した。onClearは廃止。
  //
  // レイアウト・作成条件・経過時間表示（2026-09-01追加、15-DESIGN-instance-provisioning.md
  // 参照）: 実機確認で、進捗画面が画面幅いっぱいに間延びして表示される・タイトルが無い・
  // 作成条件や経過時間が確認できない、という指摘を受けて追加した。経過時間はサーバーへの
  // ポーリング間隔（既定5秒）とは独立して、ローカルのsetIntervalで1秒ごとに表示だけを
  // 更新する（started_atとDate.now()の差分をその場で計算するだけで、追加の通信は発生しない）。
  //
  // 「完了」専用画面の廃止（2026-09-01変更、design_log参照）: 従来status="succeeded"のみ
  // 別構成（result由来の概要dl+OKボタンのみ）だったが、将来のリバースプロキシ設定導線を
  // 完了状態の進捗確認画面から続けて追加しやすくするため、他状態と同じレイアウト
  // （タイトル・作成条件・ステップ一覧）へ統合した。成功時のticking停止時に`now`を
  // 1回スナップショットし、「所要時間」として表示する（以後は更新しない）。`result`は
  // 将来のリバースプロキシ導線等での再利用を見込みprop型としては残すが、この画面では
  // 描画しない。

  import { onDestroy } from "svelte";
  import ConfirmDialog from "./ConfirmDialog.svelte";

  export interface ProgressStep {
    name: string;
    state: "done" | "in_progress" | "pending" | "failed";
  }

  export interface ProvisioningResult {
    display_name: string;
    host_id: string;
    product: string;
    version: string;
    url: string;
  }

  export interface Provisioning {
    status: "running" | "succeeded" | "failed" | "cancelled";
    steps: ProgressStep[];
    message?: string | null;
    detail?: string | null;
    display_name?: string;
    host_id?: string;
    product?: string;
    base_image?: string;
    relative_url_root?: string;
    started_at?: string;
    result?: ProvisioningResult;
    publish_warning?: boolean; // OPB-REQ-F0704改訂（#20）: 公開設定に関する警告
  }

  export let provisioning: Provisioning;
  export let onCancel: () => void = () => {};
  export let onKeep: () => void = () => {};
  export let onDiscard: () => void = () => {};
  export let onAcknowledge: () => void = () => {};

  let showDetail = false;
  let discardConfirmOpen = false;

  const TITLES: Record<Provisioning["status"], string> = {
    running: "新規インスタンス作成中",
    succeeded: "作成が完了しました",
    failed: "作成に失敗しました",
    cancelled: "作成を中止しました",
  };
  $: title = TITLES[provisioning.status];

  // OPB-REQ-F0712・F0713（#20）: 公開設定に関する警告を伴う成功は、messageを失敗時のエラーと
  // 区別して警告として表示し、detail（技術的な出力）がある場合は既存の「詳細を見る」トグルを
  // 再利用して確認できるようにする（1D-DESIGN-proxyhub.md「5.7 フロントエンド」）。
  $: isPublishWarning = provisioning.status === "succeeded" && provisioning.publish_warning === true;
  $: messageTone = isPublishWarning ? "warning" : "error";

  let now = Date.now();
  let intervalId: ReturnType<typeof setInterval> | undefined;

  function startTicking(): void {
    stopTicking();
    now = Date.now();
    intervalId = setInterval(() => {
      now = Date.now();
    }, 1000);
  }

  function stopTicking(): void {
    if (intervalId !== undefined) {
      clearInterval(intervalId);
      intervalId = undefined;
    }
  }

  // 直前に処理した状態。成功後もポーリングが同じ成功状態を新しいオブジェクトとして返し続ける
  // ため、状態が変わったときだけ処理し、所要時間のスナップショットを取り直さない（#154）。
  let lastStatus: Provisioning["status"] | undefined;

  $: if (provisioning.status !== lastStatus) {
    lastStatus = provisioning.status;
    if (provisioning.status === "running") {
      if (intervalId === undefined) startTicking();
    } else {
      stopTicking();
      if (provisioning.status === "succeeded") {
        // 成功状態へ切り替わった時点のスナップショットで所要時間の目安を計算する
        // （正確な計測は求めない、started_atとの差分で十分という方針）。
        now = Date.now();
      }
    }
  }

  onDestroy(stopTicking);

  function formatElapsed(startedAt: string | undefined, currentMs: number): string {
    if (!startedAt) return "";
    const diffSec = Math.max(0, Math.floor((currentMs - new Date(startedAt).getTime()) / 1000));
    const min = Math.floor(diffSec / 60);
    const sec = diffSec % 60;
    return min > 0 ? `${min}分${sec}秒` : `${sec}秒`;
  }

  $: elapsedText = formatElapsed(provisioning.started_at, now);
</script>

<div class="mx-auto max-w-xl space-y-6 p-6 text-sm text-white">
  <h1 class="text-lg font-semibold">{title}</h1>

  <dl class="space-y-2">
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">表示名</dt>
      <dd>{provisioning.display_name}</dd>
    </div>
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">対象ホスト</dt>
      <dd>{provisioning.host_id}</dd>
    </div>
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">製品</dt>
      <dd>{provisioning.product}</dd>
    </div>
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">イメージ</dt>
      <dd>{provisioning.base_image}</dd>
    </div>
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">公開パス</dt>
      <dd>{provisioning.relative_url_root}</dd>
    </div>
  </dl>

  {#if provisioning.status === "running"}
    <p class="text-gray-400">経過時間: {elapsedText}</p>
  {:else if provisioning.status === "succeeded"}
    <p class="text-gray-400">所要時間: {elapsedText}</p>
  {/if}

  <ul role="list" class="space-y-1">
    {#each provisioning.steps as step (step.name)}
      <li role="listitem" class="flex items-center justify-between gap-4 rounded-lg px-3 py-2 bg-gray-800">
        <span>{step.name}</span>
        {#if step.state === "done"}
          <span data-testid="step-done" class="text-green-400">✓</span>
        {:else if step.state === "in_progress"}
          <span data-testid="step-in-progress" class="text-blue-400">実行中…</span>
        {:else if step.state === "failed"}
          <span data-testid="step-failed" class="text-red-400">✕</span>
        {/if}
      </li>
    {/each}
  </ul>
  {#if provisioning.message}
    <p
      data-testid="provisioning-message"
      data-tone={messageTone}
      class={messageTone === "warning" ? "text-amber-400" : "text-red-400"}
    >
      {provisioning.message}
    </p>
  {/if}
  {#if showDetail && provisioning.detail}
    <pre class="whitespace-pre-wrap rounded-lg bg-gray-800 p-3 text-xs text-gray-400">{provisioning.detail}</pre>
  {/if}
  <div class="flex justify-end gap-2">
    {#if provisioning.status === "running"}
      <button
        type="button"
        on:click={onCancel}
        class="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-500"
      >
        作成中止
      </button>
    {:else if provisioning.status === "succeeded"}
      {#if isPublishWarning && provisioning.detail}
        <button
          type="button"
          on:click={() => (showDetail = !showDetail)}
          class="rounded-lg px-4 py-2 text-sm font-medium text-white hover:bg-gray-700"
        >
          {showDetail ? "詳細を閉じる" : "詳細を見る"}
        </button>
      {/if}
      <button
        type="button"
        on:click={onAcknowledge}
        class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500"
      >
        OK
      </button>
    {:else}
      {#if provisioning.detail}
        <button
          type="button"
          on:click={() => (showDetail = !showDetail)}
          class="rounded-lg px-4 py-2 text-sm font-medium text-white hover:bg-gray-700"
        >
          {showDetail ? "詳細を閉じる" : "詳細を見る"}
        </button>
      {/if}
      <button
        type="button"
        on:click={onKeep}
        class="rounded-lg bg-gray-700 px-4 py-2 text-sm font-medium text-white hover:bg-gray-600"
      >
        維持して終了
      </button>
      <button
        type="button"
        on:click={() => (discardConfirmOpen = true)}
        class="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-500"
      >
        破棄して終了
      </button>
    {/if}
  </div>
</div>

<ConfirmDialog
  open={discardConfirmOpen}
  title="ワークスペースを破棄します"
  message={`ワークスペース『${provisioning.display_name}』が削除されます。本当によろしいですか`}
  onConfirm={() => {
    discardConfirmOpen = false;
    onDiscard();
  }}
  onCancel={() => (discardConfirmOpen = false)}
/>
