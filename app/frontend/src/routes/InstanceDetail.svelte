<script lang="ts">
  // InstanceDetail.svelte: インスタンス詳細画面（情報表示）
  // 対応要件: OPB-REQ-F0504, F0801〜F0804
  // プラグイン管理（1G-DESIGN-plugin-management.md 2.1節・8節）: 「概要」「プラグイン管理」の
  // タブを持つ。表示中のインスタンスの反映の実行中は、起動・停止を無効化する。
  // 1E-DESIGN-instance-detail-display.md参照。App.svelteのHeader・SideMenuはそのまま維持し、
  // <main>の中身のみがこのコンポーネントへ切り替わる（instanceCreateと同じ構造）。
  import { onMount } from "svelte";
  import { basePath, notifySessionExpired } from "../stores/session";
  import { currentView } from "../stores/currentView";
  import ConfirmDialog from "../lib/components/ConfirmDialog.svelte";
  import PluginManager from "../lib/components/PluginManager.svelte";
  import { pluginReflect } from "../stores/backgroundOperations";

  export let targetId: string;

  interface PluginInfo {
    name: string;
    source: string | null;
    ref: string | null;
  }
  interface ContainerInfo {
    name: string | null;
    state: "running" | "stopped" | "unknown";
  }
  interface DbConnectionInfo {
    host: string;
    port: number;
    published_port: number | null;
  }
  interface DiskUsageInfo {
    workspace_bytes: number;
    db_volume_bytes: number | null;
    disk_total_bytes: number;
    disk_used_bytes: number;
    disk_avail_bytes: number;
  }
  interface TargetDetail {
    id: string;
    display_name: string;
    host_id: string;
    workspace_path: string;
    product: string | null;
    redmine_version: string | null;
    ruby_version: string | null;
    plugins: PluginInfo[] | null;
    redmine_container: ContainerInfo | null;
    db_container: ContainerInfo | null;
    db_connection: DbConnectionInfo | null;
    disk_usage: DiskUsageInfo | null;
    publish_status: "normal" | "abnormal" | "unconfigured" | null;
    publish_url: string | null;
    detail_error: string | null;
  }

  let detail: TargetDetail | null = null;

  type Tab = "overview" | "plugins";
  let activeTab: Tab = "overview";
  let reservationCount = 0;

  // 表示中のインスタンスの反映が実行中か（OPB-REQ-F0813）
  $: reflecting = $pluginReflect.status === "running" && $pluginReflect.target_id === targetId;
  let loading = true;
  let showErrorDetail = false;

  // OPB-REQ-F0805〜F0809: 1F-DESIGN-instance-operations.md参照。
  type OperationAction = "start" | "stop" | "retry";
  let confirmAction: OperationAction | null = null;
  let operationRunning = false;
  let operationResult: { ok: boolean; message: string; detail: string | null } | null = null;
  let showOperationDetail = false;

  const confirmMessages: Record<OperationAction, string> = {
    start: "インスタンスを起動しますか？",
    stop: "インスタンスを停止しますか？",
    retry: "公開設定の再試行を行いますか？",
  };

  const actionPaths: Record<OperationAction, string> = {
    start: "start",
    stop: "stop",
    retry: "publish-retry",
  };

  // 起動・停止はトグル表示とする。redmine/dbいずれかがrunningなら「停止」、それ以外
  // （両方stopped・unknown・取得できません含む）は「起動」を表示する（ユーザー確認済み）。
  $: isAnyContainerRunning =
    detail?.redmine_container?.state === "running" ||
    detail?.db_container?.state === "running";

  // 反映の確認ダイアログの「稼働中」は、Redmineのコンテナで判断する（agentと同じ基準。
  // 1G-DESIGN-plugin-management.md 4.1節）
  $: isRedmineRunning = detail?.redmine_container?.state === "running";

  // OPB-REQ-F0802: 確定要件の文言どおり「正常/異常/不明」とする（InstanceList一覧の
  // 「正常/停止/不明」とは異なる、1E-DESIGN-instance-detail-display.md参照）。
  const containerStateDisplay: Record<
    "running" | "stopped" | "unknown",
    { label: string; state: "normal" | "abnormal" | "unknown"; textClass: string }
  > = {
    running: { label: "正常", state: "normal", textClass: "text-green-400" },
    stopped: { label: "異常", state: "abnormal", textClass: "text-red-400" },
    unknown: { label: "不明", state: "unknown", textClass: "text-gray-400" },
  };

  const publishStatusDisplay: Record<
    "normal" | "abnormal" | "unconfigured",
    { label: string; textClass: string }
  > = {
    normal: { label: "正常", textClass: "text-green-400" },
    abnormal: { label: "異常", textClass: "text-red-400" },
    unconfigured: { label: "未設定", textClass: "text-gray-400" },
  };

  const productLabel: Record<string, string> = {
    redmine: "Redmine",
    redmica: "RedMica",
  };

  function formatBytes(bytes: number): string {
    const units = ["B", "K", "M", "G", "T"];
    let value = bytes;
    let unitIndex = 0;
    while (value >= 1024 && unitIndex < units.length - 1) {
      value /= 1024;
      unitIndex += 1;
    }
    return `${value.toFixed(value >= 10 || unitIndex === 0 ? 0 : 1)}${units[unitIndex]}`;
  }

  function percentOf(part: number, total: number): string {
    if (total <= 0) return "0.0%";
    return `${((part / total) * 100).toFixed(1)}%`;
  }

  async function load(): Promise<void> {
    loading = true;
    const response = await fetch(`${basePath()}/api/targets/${targetId}`, {
      credentials: "include",
    });
    if (!response.ok) {
      if (response.status === 401) {
        notifySessionExpired(); // OPB-REQ-F0409
      }
      loading = false;
      return;
    }
    detail = (await response.json()) as TargetDetail;
    loading = false;
  }

  async function loadReservationCount(): Promise<void> {
    const response = await fetch(`${basePath()}/api/targets/${targetId}/plugin-reservations`, {
      credentials: "include",
    });
    if (!response.ok) return;
    const body = (await response.json()) as { reservations?: unknown };
    reservationCount = Array.isArray(body.reservations) ? body.reservations.length : 0;
  }

  onMount(async () => {
    await load();
    await loadReservationCount();
  });

  function selectTab(tab: Tab): void {
    activeTab = tab;
  }

  function backToList(): void {
    currentView.set("home");
  }

  async function runOperation(action: OperationAction): Promise<void> {
    confirmAction = null;
    operationRunning = true;
    operationResult = null;
    showOperationDetail = false;
    const response = await fetch(
      `${basePath()}/api/targets/${targetId}/${actionPaths[action]}`,
      { method: "POST", credentials: "include" },
    );
    operationRunning = false;
    if (!response.ok) {
      if (response.status === 401) {
        notifySessionExpired(); // OPB-REQ-F0409
        return;
      }
      operationResult = { ok: false, message: "操作に失敗しました", detail: null };
      return;
    }
    const body = (await response.json()) as {
      ok: boolean;
      message: string;
      detail: string | null;
    };
    operationResult = body;
    if (body.ok) {
      await load();
    }
  }
</script>

<div class="mx-auto max-w-4xl space-y-4 p-6 text-sm text-white">
  <div>
    <button
      type="button"
      data-testid="back-to-list"
      on:click={backToList}
      class="text-xs text-gray-400 hover:text-gray-200"
    >
      &larr; 一覧へ戻る
    </button>
    {#if detail}
      <h1 class="text-lg font-semibold mt-1">{detail.display_name} のインスタンス詳細</h1>
    {/if}
  </div>

  {#if loading}
    <p class="text-gray-400">読み込み中...</p>
  {:else if detail}
    <div role="tablist" class="flex gap-1 border-b border-gray-700">
      <button
        type="button"
        role="tab"
        id="tab-overview"
        aria-selected={activeTab === "overview"}
        aria-controls="tabpanel-overview"
        on:click={() => selectTab("overview")}
        class="px-4 py-2 text-sm font-medium {activeTab === 'overview'
          ? 'border-b-2 border-blue-500 text-white'
          : 'text-gray-400 hover:text-gray-200'}"
      >
        概要
      </button>
      <button
        type="button"
        role="tab"
        id="tab-plugins"
        aria-selected={activeTab === "plugins"}
        aria-controls="tabpanel-plugins"
        on:click={() => selectTab("plugins")}
        class="flex items-center gap-2 px-4 py-2 text-sm font-medium {activeTab === 'plugins'
          ? 'border-b-2 border-blue-500 text-white'
          : 'text-gray-400 hover:text-gray-200'}"
      >
        プラグイン管理
        {#if reflecting}
          <span class="rounded bg-amber-700 px-2 py-0.5 text-xs text-amber-100">反映中</span>
        {:else if reservationCount > 0}
          <span class="rounded bg-blue-800 px-2 py-0.5 text-xs text-blue-100">予約 {reservationCount}件</span>
        {/if}
      </button>
    </div>

    {#if activeTab === "plugins"}
      <div role="tabpanel" id="tabpanel-plugins" aria-labelledby="tab-plugins">
        <PluginManager
          {targetId}
          displayName={detail.display_name}
          hostId={detail.host_id}
          plugins={detail.plugins}
          wasRunning={isRedmineRunning}
          onReservationsChange={(count) => (reservationCount = count)}
          onReflectFinished={() => void load()}
        />
      </div>
    {:else}
    <div role="tabpanel" id="tabpanel-overview" aria-labelledby="tab-overview">
    {#if detail.detail_error}
      <p data-testid="detail-error" class="text-red-400">詳細情報を取得できませんでした</p>
      <div class="flex justify-end gap-2">
        <button
          type="button"
          on:click={() => (showErrorDetail = !showErrorDetail)}
          class="rounded-lg px-4 py-2 text-sm font-medium text-white hover:bg-gray-700"
        >
          {showErrorDetail ? "詳細を閉じる" : "詳細を見る"}
        </button>
      </div>
      {#if showErrorDetail}
        <pre class="whitespace-pre-wrap rounded-lg bg-gray-800 p-3 text-xs text-gray-400">{detail.detail_error}</pre>
      {/if}
    {:else}
      <div class="space-y-6">
        <div class="grid grid-cols-2 gap-6">
        <div class="space-y-6">
          <section class="space-y-2">
            <h2 class="text-xs font-semibold uppercase text-gray-400">ワークスペース詳細</h2>
            <dl class="space-y-2 rounded-lg bg-gray-800 p-3">
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">ホスト</dt>
                <dd>{detail.host_id}</dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">ワークスペースパス</dt>
                <dd class="font-mono text-xs break-all text-right">{detail.workspace_path}</dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">製品</dt>
                <dd>{detail.product ? productLabel[detail.product] ?? detail.product : "不明"}</dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">バージョン</dt>
                <dd>{detail.redmine_version ?? "確認中"}</dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">Rubyバージョン</dt>
                <dd>{detail.ruby_version ?? "取得できません"}</dd>
              </div>
              {#if detail.disk_usage}
                <div class="flex justify-between gap-4">
                  <dt class="text-gray-400">ディスク使用量（ワークスペース）</dt>
                  <dd>
                    {formatBytes(detail.disk_usage.workspace_bytes)}
                    <span class="text-gray-400 text-xs">
                      ({percentOf(detail.disk_usage.workspace_bytes, detail.disk_usage.disk_total_bytes)})
                    </span>
                  </dd>
                </div>
                <div class="flex justify-between gap-4">
                  <dt class="text-gray-400">ディスク使用量（DBボリューム）</dt>
                  <dd>
                    {#if detail.disk_usage.db_volume_bytes !== null}
                      {formatBytes(detail.disk_usage.db_volume_bytes)}
                      <span class="text-gray-400 text-xs">
                        ({percentOf(detail.disk_usage.db_volume_bytes, detail.disk_usage.disk_total_bytes)})
                      </span>
                    {:else}
                      取得できません
                    {/if}
                  </dd>
                </div>
                <div class="flex justify-between gap-4 text-xs text-gray-500">
                  <dt>ディスク全体</dt>
                  <dd>
                    {formatBytes(detail.disk_usage.disk_total_bytes)}中
                    {formatBytes(detail.disk_usage.disk_used_bytes)}使用（空き{formatBytes(
                      detail.disk_usage.disk_avail_bytes
                    )}）
                  </dd>
                </div>
              {:else}
                <div class="flex justify-between gap-4">
                  <dt class="text-gray-400">ディスク使用量</dt>
                  <dd class="text-gray-500">取得できません</dd>
                </div>
              {/if}
            </dl>
          </section>
        </div>

        <div class="space-y-6">
          <section class="space-y-2">
            <h2 class="text-xs font-semibold uppercase text-gray-400">コンテナ状態</h2>
            <dl class="space-y-2 rounded-lg bg-gray-800 p-3">
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">redmine{#if detail.redmine_container?.name}（{detail.redmine_container.name}）{/if}</dt>
                <dd>
                  {#if detail.redmine_container}
                    <span
                      data-testid="container-state"
                      data-state={containerStateDisplay[detail.redmine_container.state].state}
                      class={containerStateDisplay[detail.redmine_container.state].textClass}
                    >
                      {containerStateDisplay[detail.redmine_container.state].label}
                    </span>
                  {:else}
                    <span class="text-gray-500">取得できません</span>
                  {/if}
                </dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">db{#if detail.db_container?.name}（{detail.db_container.name}）{/if}</dt>
                <dd>
                  {#if detail.db_container}
                    <span
                      data-testid="container-state"
                      data-state={containerStateDisplay[detail.db_container.state].state}
                      class={containerStateDisplay[detail.db_container.state].textClass}
                    >
                      {containerStateDisplay[detail.db_container.state].label}
                    </span>
                  {:else}
                    <span class="text-gray-500">取得できません</span>
                  {/if}
                </dd>
              </div>
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">DB接続情報</dt>
                <dd>
                  {#if detail.db_connection}
                    {detail.db_connection.host}:{detail.db_connection.port}
                    {#if detail.db_connection.published_port}
                      <br /><span class="text-xs text-gray-400">
                        外部公開: {detail.db_connection.published_port}
                      </span>
                    {/if}
                  {:else}
                    <span class="text-gray-500">取得できません</span>
                  {/if}
                </dd>
              </div>
            </dl>
          </section>
          <section class="space-y-2">
            <h2 class="text-xs font-semibold uppercase text-gray-400">公開設定</h2>
            <dl class="space-y-2 rounded-lg bg-gray-800 p-3">
              <div class="flex justify-between gap-4">
                <dt class="text-gray-400">状態</dt>
                <dd>
                  {#if detail.publish_status}
                    <span
                      data-testid="publish-status"
                      data-state={detail.publish_status}
                      class={publishStatusDisplay[detail.publish_status].textClass}
                    >
                      {publishStatusDisplay[detail.publish_status].label}
                    </span>
                  {:else}
                    <span class="text-gray-500">取得できません</span>
                  {/if}
                </dd>
              </div>
              {#if detail.publish_status === "normal" && detail.publish_url}
                <div class="flex justify-between gap-4">
                  <dt class="text-gray-400">公開URL</dt>
                  <dd>
                    <a href={detail.publish_url} class="text-blue-400 hover:underline">{detail.publish_url}</a>
                  </dd>
                </div>
              {/if}
            </dl>
          </section>
        </div>
      </div>
        <section class="space-y-2">
          <div class="flex items-center justify-between gap-4">
            <h2 class="text-xs font-semibold uppercase text-gray-400">導入済みプラグイン</h2>
            <button
              type="button"
              on:click={() => selectTab("plugins")}
              class="text-xs text-blue-400 hover:underline"
            >
              プラグイン管理へ →
            </button>
          </div>
          <ul role="list" class="space-y-1 rounded-lg bg-gray-800 p-3">
            {#if detail.plugins && detail.plugins.length > 0}
              {#each detail.plugins as plugin (plugin.name)}
                <li class="flex justify-between gap-4">
                  <span>{plugin.name}</span>
                  <span class="text-xs text-right min-w-0 break-all">
                    {#if plugin.source}
                      <!-- https:// で始まる場合だけリンクにする（javascript: 等をリンクにしない、6.4節） -->
                      {#if plugin.source.startsWith("https://")}
                        <a href={plugin.source} class="text-blue-400 hover:underline">{plugin.source}</a>
                      {:else}
                        <span>{plugin.source}</span>
                      {/if}
                      {#if plugin.ref}
                        <span class="text-gray-400">({plugin.ref})</span>
                      {/if}
                    {:else}
                      <span class="text-gray-400">[手動配置]</span>
                    {/if}
                  </span>
                </li>
              {/each}
            {:else if detail.plugins === null}
              <li class="text-gray-500">取得できません</li>
            {:else}
              <li class="text-gray-500">導入済みプラグインはありません</li>
            {/if}
          </ul>
        </section>
        <section class="space-y-2">
          <h2 class="text-xs font-semibold uppercase text-gray-400">操作</h2>
          {#if operationResult}
            <p
              data-testid="operation-result"
              class={operationResult.ok ? "text-green-400" : "text-red-400"}
            >
              {operationResult.message}
            </p>
            {#if operationResult.detail}
              <div class="flex justify-end gap-2">
                <button
                  type="button"
                  data-testid="operation-detail-toggle"
                  on:click={() => (showOperationDetail = !showOperationDetail)}
                  class="rounded-lg px-4 py-2 text-sm font-medium text-white hover:bg-gray-700"
                >
                  {showOperationDetail ? "詳細を閉じる" : "詳細を見る"}
                </button>
              </div>
              {#if showOperationDetail}
                <pre data-testid="operation-detail" class="whitespace-pre-wrap rounded-lg bg-gray-800 p-3 text-xs text-gray-400">{operationResult.detail}</pre>
              {/if}
            {/if}
          {/if}
          {#if reflecting}
            <p class="text-amber-400">プラグインの反映中のため、起動・停止はできません</p>
          {/if}
          <div class="flex items-center gap-2">
            {#if operationRunning}
              <span
                data-testid="operation-spinner"
                class="h-4 w-4 animate-spin rounded-full border-2 border-gray-400 border-t-transparent"
              ></span>
              <span class="text-gray-400">実行中…</span>
            {/if}
            {#if isAnyContainerRunning}
              <button
                type="button"
                data-testid="stop-button"
                disabled={operationRunning || reflecting}
                on:click={() => (confirmAction = "stop")}
                class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 disabled:opacity-50"
              >
                停止
              </button>
            {:else}
              <button
                type="button"
                data-testid="start-button"
                disabled={operationRunning || reflecting}
                on:click={() => (confirmAction = "start")}
                class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 disabled:opacity-50"
              >
                起動
              </button>
            {/if}
            {#if detail.publish_status === "abnormal"}
              <button
                type="button"
                data-testid="publish-retry-button"
                disabled={operationRunning}
                on:click={() => (confirmAction = "retry")}
                class="rounded-lg bg-gray-700 px-4 py-2 text-sm font-medium text-white hover:bg-gray-600 disabled:opacity-50"
              >
                公開設定を再試行
              </button>
            {/if}
          </div>
        </section>
      </div>
    {/if}
    </div>
    {/if}
  {/if}

  <ConfirmDialog
    open={confirmAction !== null}
    title="操作の確認"
    message={confirmAction ? confirmMessages[confirmAction] : ""}
    onConfirm={() => confirmAction && runOperation(confirmAction)}
    onCancel={() => (confirmAction = null)}
  />
</div>
