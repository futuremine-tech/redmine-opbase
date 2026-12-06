<script lang="ts">
  // App.svelte: currentUserを見てLogin / (SideMenu+LogoutButton+Home)を出し分ける
  // 対応要件: OPB-REQ-F0401〜OPB-REQ-F0405
  import { onMount } from "svelte";
  import { currentUser, restoreSession } from "./stores/session";
  import { currentView } from "./stores/currentView";
  import { selectedTarget } from "./stores/selectedTarget";
  import {
    startPolling as startOperationsPolling,
    stopPolling as stopOperationsPolling,
  } from "./stores/backgroundOperations";
  import { menuItems } from "./lib/menu.config";
  import SideMenu from "./lib/components/SideMenu.svelte";
  import Header from "./lib/components/Header.svelte";
  import Login from "./routes/Login.svelte";
  import Home from "./routes/Home.svelte";
  import InstanceCreate from "./routes/InstanceCreate.svelte";
  import InstanceDetail from "./routes/InstanceDetail.svelte";

  let sessionChecked = false;

  onMount(async () => {
    await restoreSession();
    sessionChecked = true;
  });

  // インスタンス作成の進捗ポーリング（OPB-REQ-F0703, F0704）は、targets.ts/events.tsと
  // 異なりコンポーネントのonMount/onDestroyには紐づけず、ログイン状態（currentUser）に連動
  // させる（画面を見ていなくても進捗把握が継続する設計）。セッション復元・ログイン画面からの
  // ログインのいずれでも開始し、ログアウト・セッション切れ（OPB-REQ-F0409）で停止する（#153）。
  $: if ($currentUser) {
    startOperationsPolling();
  } else {
    stopOperationsPolling();
  }
</script>

{#if !sessionChecked}
  <div class="flex h-screen items-center justify-center bg-gray-900 text-gray-300">
    読み込み中...
  </div>
{:else if $currentUser}
  <div class="flex h-screen flex-col">
    <Header />
    <div class="flex flex-1 overflow-hidden bg-gray-900">
      <SideMenu items={menuItems} />
      <main class="flex-1 overflow-auto">
        {#if $currentView === "instanceCreate"}
          <InstanceCreate />
        {:else if $currentView === "instanceDetail" && $selectedTarget !== null}
          <InstanceDetail targetId={$selectedTarget} />
        {:else}
          <Home />
        {/if}
      </main>
    </div>
  </div>
{:else}
  <Login />
{/if}
