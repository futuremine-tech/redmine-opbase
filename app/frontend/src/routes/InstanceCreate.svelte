<script lang="ts">
  // InstanceCreate.svelte: provisioningストアの状態に応じてフォーム/進捗表示を切り替える
  // 対応要件: OPB-REQ-F0704, F0705
  //
  // provisioningストアはモジュールレベル（stores/backgroundOperations.ts）であり、
  // このコンポーネントのマウント/アンマウントとは独立して状態を保持し続けるため、
  // 画面遷移で進捗ポーリング自体が失われることはない（進捗ポーリング自体はApp.svelteが
  // restoreSession成功後に一度だけstartPollingしている）。

  import { provisioning, cancel, discard, keep, acknowledgeCompletion } from "../stores/backgroundOperations";
  import { currentView } from "../stores/currentView";
  import InstanceCreateForm from "../lib/components/InstanceCreateForm.svelte";
  import InstanceCreateProgress from "../lib/components/InstanceCreateProgress.svelte";

  // 「OK」押下時はHome画面へ遷移する（2026-09-01追加、OPB-REQ-F0704。作成したインスタンスが
  // Home画面のインスタンス一覧へ反映されたことをその場で確認できるようにするため）。
  function handleAcknowledge(): void {
    acknowledgeCompletion();
    currentView.set("home");
  }
</script>

{#if $provisioning.status === "idle"}
  <InstanceCreateForm />
{:else}
  <InstanceCreateProgress
    provisioning={$provisioning}
    onCancel={cancel}
    onKeep={keep}
    onDiscard={discard}
    onAcknowledge={handleAcknowledge}
  />
{/if}
