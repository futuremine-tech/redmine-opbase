<script lang="ts">
  // ConfirmDialog.svelte: 手組みTailwindモーダル（概要+実行/キャンセル）
  // 対応要件: OPB-REQ-F0705, F0706
  //
  // flowbite-svelteは使わない（既存UIとの視覚的一貫性を優先、design_log.md参照）。
  // このプロジェクト最初のモーダルUI。onConfirm/onCancelはコールバックprops
  // （Svelte 5でcomponent.$on()が廃止されているため、VersionTagCombobox.svelteの
  // 動作確認時の判明に倣いカスタムイベントではなくコールバックpropsを採用）。
  //
  // 汎用化（2026-09-04、18-DESIGN-provisioning-failure-recovery.md参照）: 「破棄して終了」
  // の確認ダイアログに再利用するため、summary（既存のdl表示）を任意化しmessage（単純な
  // 警告文表示）を追加した。titleはデフォルト値を持たせ、既存の呼び出し元（作成開始確認）は
  // 無変更で済むようにしている。

  export interface ConfirmSummary {
    display_name: string;
    host_id: string;
    product: string;
    base_image: string;
    relative_url_root: string;
  }

  export let open: boolean = false;
  export let title: string = "この内容で作成します";
  export let summary: ConfirmSummary | undefined = undefined;
  export let message: string | undefined = undefined;
  export let onConfirm: () => void = () => {};
  export let onCancel: () => void = () => {};
</script>

{#if open}
  <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
    <div role="dialog" aria-modal="true" class="w-full max-w-md rounded-lg bg-gray-800 p-6 text-white shadow-xl">
      <h2 class="mb-4 text-lg font-semibold">{title}</h2>
      {#if summary}
        <dl class="mb-6 space-y-2 text-sm">
          <div class="flex justify-between gap-4">
            <dt class="text-gray-400">表示名</dt>
            <dd>{summary.display_name}</dd>
          </div>
          <div class="flex justify-between gap-4">
            <dt class="text-gray-400">対象ホスト</dt>
            <dd>{summary.host_id}</dd>
          </div>
          <div class="flex justify-between gap-4">
            <dt class="text-gray-400">製品</dt>
            <dd>{summary.product}</dd>
          </div>
          <div class="flex justify-between gap-4">
            <dt class="text-gray-400">イメージ</dt>
            <dd>{summary.base_image}</dd>
          </div>
          <div class="flex justify-between gap-4">
            <dt class="text-gray-400">公開パス</dt>
            <dd>{summary.relative_url_root}</dd>
          </div>
        </dl>
      {:else if message}
        <p class="mb-6 text-sm">{message}</p>
      {/if}
      <div class="flex justify-end gap-2">
        <button
          type="button"
          on:click={onCancel}
          class="rounded-lg px-4 py-2 text-sm font-medium text-white hover:bg-gray-700"
        >
          キャンセル
        </button>
        <button
          type="button"
          on:click={onConfirm}
          class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500"
        >
          実行
        </button>
      </div>
    </div>
  </div>
{/if}
