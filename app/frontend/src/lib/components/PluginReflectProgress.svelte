<script lang="ts">
  // PluginReflectProgress.svelte: プラグインの反映の進捗・結果
  // 対応要件: OPB-REQ-F0812, F0814, F0817, F0820（1G-DESIGN-plugin-management.md 2.4節）
  //
  // 見た目・経過時間の表示・「詳細を見る」は InstanceCreateProgress.svelte と同じ方針。
  // 経過時間はローカルのsetIntervalで1秒ごとに表示だけを更新する（追加の通信はしない）。
  // 表示する文字列はすべてテキストとして埋め込む（{@html}を使わない、6.4節）。

  import { onDestroy } from "svelte";
  import type { PluginReflectState, PluginReservation } from "../../stores/backgroundOperations";

  export let job: PluginReflectState;
  export let onCancel: () => void = () => {};
  export let onClose: () => void = () => {};
  export let onAcknowledge: () => void = () => {};

  let showDetail = false;

  const TITLES: Record<PluginReflectState["status"], string> = {
    idle: "",
    running: "プラグインを反映中",
    succeeded: "反映が完了しました",
    failed: "反映に失敗しました",
    cancelled: "反映を中止しました",
  };

  const KIND_LABELS: Record<PluginReservation["kind"], string> = {
    add: "追加",
    update: "更新",
    delete: "削除",
  };

  const KIND_CLASSES: Record<PluginReservation["kind"], string> = {
    add: "bg-green-800 text-green-100",
    update: "bg-blue-800 text-blue-100",
    delete: "bg-red-800 text-red-100",
  };

  $: title = TITLES[job.status];
  $: steps = job.steps ?? [];
  $: reservations = job.reservations ?? [];
  $: finished = job.status === "failed" || job.status === "cancelled";
  // 復元のステップが失敗した場合、または実行中のステップが残ったまま終わった場合（agentとの
  // 通信断・agentの再起動）は、インスタンスの状態がどちらとも言えないため表示しない
  $: stateUnknown =
    steps.some((s) => s.rollback && s.state === "failed") ||
    steps.some((s) => s.state === "in_progress");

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

  // 状態が変わったときだけ処理する（ポーリングごとの新しいオブジェクトで所要時間を取り直さない）
  let lastStatus: PluginReflectState["status"] | undefined;

  $: if (job.status !== lastStatus) {
    lastStatus = job.status;
    if (job.status === "running") {
      if (intervalId === undefined) startTicking();
    } else {
      stopTicking();
      now = Date.now();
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

  $: elapsedText = formatElapsed(job.started_at, now);
</script>

<div class="mx-auto max-w-xl space-y-6 p-6 text-sm text-white">
  <h2 class="text-lg font-semibold">{title}</h2>

  <dl class="space-y-2">
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">表示名</dt>
      <dd>{job.display_name ?? ""}</dd>
    </div>
    <div class="flex justify-between gap-4">
      <dt class="text-gray-400">対象ホスト</dt>
      <dd>{job.host_id ?? ""}</dd>
    </div>
  </dl>

  <div class="space-y-1">
    <p class="text-gray-400">変更内容</p>
    <ul class="space-y-1">
      {#each reservations as r, i (i)}
        <li data-testid="reflect-reservation" class="flex items-center gap-2">
          <span class="rounded px-2 py-0.5 text-xs {KIND_CLASSES[r.kind]}">{KIND_LABELS[r.kind]}</span>
          <span>{r.name}</span>
        </li>
      {/each}
    </ul>
  </div>

  {#if job.status === "running"}
    <p class="text-gray-400">経過時間: {elapsedText}</p>
  {:else}
    <p class="text-gray-400">所要時間: {elapsedText}</p>
  {/if}

  <ul role="list" class="space-y-1">
    {#each steps as step, i (i)}
      <li
        data-testid="reflect-step"
        data-rollback={step.rollback ? "true" : "false"}
        class="flex items-center justify-between gap-4 rounded-lg px-3 py-2 {step.rollback
          ? 'bg-amber-950'
          : 'bg-gray-800'}"
      >
        <span>{step.name}</span>
        {#if step.state === "done"}
          <span data-testid="step-done" class="text-green-400">✓</span>
        {:else if step.state === "in_progress" && job.status === "running"}
          <span data-testid="step-in-progress" class="text-blue-400">実行中…</span>
        {:else if step.state === "in_progress"}
          <!-- 終了後に実行中のまま残ったステップ（agentとの通信断・agentの停止。1G-DESIGN 2.4節） -->
          <span data-testid="step-interrupted" class="text-amber-400">中断</span>
        {:else if step.state === "failed"}
          <span data-testid="step-failed" class="text-red-400">✕</span>
        {:else if job.status === "running"}
          <span class="text-gray-500">—</span>
        {:else}
          <span class="text-gray-500">実行せず</span>
        {/if}
      </li>
    {/each}
  </ul>

  {#if finished}
    {#if job.message}
      <p data-testid="reflect-message" class="text-red-400">{job.message}</p>
    {/if}
    {#if !stateUnknown}
      <p data-testid="instance-state">
        インスタンスの状態:
        {job.was_running ? "稼働中（反映前の状態に戻しました）" : "停止中（反映前の状態のまま）"}
      </p>
    {/if}
    <p class="text-gray-400">予約はそのまま残っています。</p>
    {#if showDetail && job.detail}
      <pre
        data-testid="reflect-detail"
        class="whitespace-pre-wrap rounded-lg bg-gray-800 p-3 text-xs text-gray-400">{job.detail}</pre>
    {/if}
  {/if}

  <div class="flex justify-end gap-2">
    {#if job.status === "running"}
      <button
        type="button"
        on:click={onCancel}
        class="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-500"
      >
        反映中止
      </button>
    {:else if job.status === "succeeded"}
      <button
        type="button"
        on:click={onAcknowledge}
        class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500"
      >
        OK
      </button>
    {:else if finished}
      {#if job.detail}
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
        on:click={onClose}
        class="rounded-lg bg-gray-700 px-4 py-2 text-sm font-medium text-white hover:bg-gray-600"
      >
        閉じる
      </button>
    {/if}
  </div>
</div>
