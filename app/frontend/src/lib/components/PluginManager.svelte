<script lang="ts">
  // PluginManager.svelte: インスタンス詳細画面の「プラグイン管理」タブ
  // 対応要件: OPB-REQ-F0810〜F0815, F0819（1G-DESIGN-plugin-management.md 2.2節〜2.4節・8節）
  //
  // 予約の操作はbackendのAPIを呼び、応答の予約一覧をそのまま表示する。入力値の検証
  // （pluginInput.ts）は入力中の表示のためのもので、防御はbackend・agentで行う（6.2節）。
  // 反映ジョブ（pluginReflectストア）が表示中のインスタンスのものである間は、予約の区画の
  // 代わりに進捗（PluginReflectProgress）を表示する。
  // 表示する文字列はすべてテキストとして埋め込む（{@html}を使わない、6.4節）。

  import { onMount } from "svelte";
  import { basePath, notifySessionExpired } from "../../stores/session";
  import {
    acknowledgePluginReflect,
    cancelPluginReflect,
    fetchOperations,
    pluginReflect,
    type PluginReservation,
  } from "../../stores/backgroundOperations";
  import { deriveName, validateName, validateRef, validateUrl } from "../pluginInput";
  import PluginReflectProgress from "./PluginReflectProgress.svelte";

  interface PluginInfo {
    name: string;
    source: string | null;
    ref: string | null;
  }

  export let targetId: string;
  export let displayName: string;
  export let hostId: string;
  export let plugins: PluginInfo[] | null;
  export let wasRunning: boolean;
  export let onReservationsChange: (count: number) => void = () => {};
  export let onReflectFinished: () => void = () => {};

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

  const START_ERROR_MESSAGES: Record<string, string> = {
    job_running: "他の処理（新規作成またはプラグインの反映）が実行中です",
    operation_in_progress: "このインスタンスで他の操作を実行中です",
    no_reservations: "予約がありません",
  };

  let reservations: PluginReservation[] = [];

  // 追加・更新の入力
  let url = "";
  let ref = "";
  let name = "";
  let serverErrors: Record<string, string> = {};

  // 反映の開始
  let confirmOpen = false;
  let residualBackup: { display_name: string; host_id: string; created_at: string } | null = null;
  let reflectError: string | null = null;
  let busy = false;

  const residualTitleId = `residual-title-${Math.random().toString(36).slice(2)}`;
  const confirmTitleId = `confirm-title-${Math.random().toString(36).slice(2)}`;

  $: installedNames = new Set((plugins ?? []).map((p) => p.name));
  $: reservedByName = new Map(reservations.map((r) => [r.name, r]));

  $: urlError = url ? validateUrl(url) : null;
  $: refError = ref ? validateRef(ref) : null;
  $: derivedName = url && !urlError ? deriveName(url) : null;
  $: nameError = name
    ? validateName(name)
    : url && !urlError && derivedName === null
      ? "URLから名前を決められません。名前を入力してください"
      : null;
  $: effectiveName = name || derivedName;
  $: reserveKind = effectiveName && installedNames.has(effectiveName) ? "update" : "add";
  $: shownUrlError = serverErrors.url ?? urlError;
  $: shownRefError = serverErrors.ref ?? refError;
  $: shownNameError = serverErrors.name ?? nameError;
  $: canReserve = !!url && !urlError && !refError && !nameError && !!effectiveName && !busy;

  $: job = $pluginReflect;
  $: showJob = job.status !== "idle" && job.target_id === targetId;

  function setReservations(items: PluginReservation[]): void {
    reservations = items;
    onReservationsChange(items.length);
  }

  async function request(
    method: string,
    path: string,
    body?: unknown,
  ): Promise<{ status: number; data: Record<string, unknown> }> {
    const response = await fetch(`${basePath()}${path}`, {
      method,
      credentials: "include",
      ...(body !== undefined
        ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
        : {}),
    });
    if (response.status === 401) {
      notifySessionExpired(); // OPB-REQ-F0409
    }
    let data: Record<string, unknown> = {};
    try {
      data = (await response.json()) as Record<string, unknown>;
    } catch {
      data = {};
    }
    return { status: response.status, data };
  }

  const reservationsPath = () => `/api/targets/${encodeURIComponent(targetId)}/plugin-reservations`;

  async function applyReservationsResponse(
    promise: Promise<{ status: number; data: Record<string, unknown> }>,
  ): Promise<boolean> {
    const { status, data } = await promise;
    if (status < 400 && Array.isArray(data.reservations)) {
      setReservations(data.reservations as PluginReservation[]);
      return true;
    }
    if (status === 400 && data.error === "invalid_input" && data.fields) {
      serverErrors = data.fields as Record<string, string>;
    }
    return false;
  }

  async function loadReservations(): Promise<void> {
    await applyReservationsResponse(request("GET", reservationsPath()));
  }

  onMount(() => {
    void loadReservations();
  });

  function clearServerErrors(): void {
    serverErrors = {};
  }

  async function reserveDelete(pluginName: string): Promise<void> {
    await applyReservationsResponse(request("POST", `${reservationsPath()}/delete`, { name: pluginName }));
  }

  async function reserveAddOrUpdate(): Promise<void> {
    busy = true;
    try {
      const ok = await applyReservationsResponse(
        request("POST", reservationsPath(), { url, ref: ref || null, name: name || null }),
      );
      if (ok) {
        url = "";
        ref = "";
        name = "";
        serverErrors = {};
      }
    } finally {
      busy = false;
    }
  }

  async function cancelReservation(pluginName: string): Promise<void> {
    await applyReservationsResponse(
      request("DELETE", `${reservationsPath()}/${encodeURIComponent(pluginName)}`),
    );
  }

  async function cancelAll(): Promise<void> {
    await applyReservationsResponse(request("DELETE", reservationsPath()));
  }

  async function startReflect(forceDiscardBackup: boolean): Promise<void> {
    confirmOpen = false;
    residualBackup = null;
    reflectError = null;
    busy = true;
    try {
      const { status, data } = await request(
        "POST",
        `/api/targets/${encodeURIComponent(targetId)}/plugin-reflect`,
        { force_discard_backup: forceDiscardBackup },
      );
      if (status < 400) {
        await fetchOperations();
        return;
      }
      if (data.error === "backup_exists" && data.backup) {
        residualBackup = data.backup as typeof residualBackup;
        return;
      }
      if (data.error === "preflight_failed" && typeof data.message === "string") {
        reflectError = data.message;
        return;
      }
      reflectError =
        START_ERROR_MESSAGES[String(data.error)] ?? "反映を開始できませんでした";
    } finally {
      busy = false;
    }
  }

  async function finishJob(succeeded: boolean): Promise<void> {
    await acknowledgePluginReflect();
    if (succeeded) onReflectFinished();
    await loadReservations();
  }

  function formatDate(value: string): string {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString("ja-JP");
  }
</script>

{#if showJob}
  <PluginReflectProgress
    {job}
    onCancel={() => void cancelPluginReflect()}
    onClose={() => void finishJob(false)}
    onAcknowledge={() => void finishJob(true)}
  />
{:else}
  <div class="space-y-8 text-sm text-white">
    <section class="space-y-2">
      <h2 class="text-base font-semibold">導入済みプラグイン</h2>
      {#if plugins === null}
        <p class="text-gray-400">導入済みプラグインを取得できていません</p>
      {:else if plugins.length === 0}
        <p class="text-gray-400">導入済みのプラグインはありません</p>
      {:else}
        <ul class="space-y-1">
          {#each plugins as plugin (plugin.name)}
            {@const reserved = reservedByName.get(plugin.name)}
            <li
              data-testid="installed-plugin"
              class="flex items-center justify-between gap-4 rounded-lg bg-gray-800 px-3 py-2"
            >
              <div class="min-w-0 space-y-0.5" class:line-through={reserved?.kind === "delete"}>
                <div class="flex items-center gap-2">
                  <span class="font-medium">{plugin.name}</span>
                  {#if reserved}
                    <span
                      data-testid="reserved-badge"
                      class="rounded px-2 py-0.5 text-xs no-underline {KIND_CLASSES[reserved.kind]}"
                    >
                      {reserved.kind === "delete" ? "削除" : "更新"}
                    </span>
                  {/if}
                </div>
                <div class="truncate text-xs text-gray-400">
                  {#if plugin.source === null}
                    [手動配置]
                  {:else if plugin.source.startsWith("https://")}
                    <a href={plugin.source} target="_blank" rel="noopener noreferrer" class="text-blue-400 hover:underline"
                      >{plugin.source}</a
                    >
                  {:else}
                    {plugin.source}
                  {/if}
                  {#if plugin.ref}（{plugin.ref}）{/if}
                </div>
              </div>
              <button
                type="button"
                disabled={reserved?.kind === "delete"}
                on:click={() => void reserveDelete(plugin.name)}
                class="shrink-0 rounded-lg bg-gray-700 px-3 py-1 text-xs font-medium hover:bg-gray-600 disabled:cursor-not-allowed disabled:opacity-50"
              >
                削除予約
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </section>

    <section class="space-y-3">
      <h2 class="text-base font-semibold">プラグインの追加・更新</h2>
      <div class="space-y-1">
        <label for="plugin-url-{targetId}" class="block text-gray-400">git URL</label>
        <input
          id="plugin-url-{targetId}"
          type="text"
          bind:value={url}
          on:input={clearServerErrors}
          placeholder="https://github.com/example/redmine_plugin.git"
          class="w-full rounded-lg bg-gray-800 px-3 py-2"
        />
        {#if url && shownUrlError}
          <p data-testid="url-error" class="text-xs text-red-400">{shownUrlError}</p>
        {:else if !url && serverErrors.url}
          <p data-testid="url-error" class="text-xs text-red-400">{serverErrors.url}</p>
        {/if}
      </div>
      <div class="space-y-1">
        <label for="plugin-ref-{targetId}" class="block text-gray-400">ref</label>
        <input
          id="plugin-ref-{targetId}"
          type="text"
          bind:value={ref}
          on:input={clearServerErrors}
          placeholder="省略時はデフォルトブランチ"
          class="w-full rounded-lg bg-gray-800 px-3 py-2"
        />
        {#if shownRefError}
          <p data-testid="ref-error" class="text-xs text-red-400">{shownRefError}</p>
        {/if}
      </div>
      <div class="space-y-1">
        <label for="plugin-name-{targetId}" class="block text-gray-400">名前</label>
        <input
          id="plugin-name-{targetId}"
          type="text"
          bind:value={name}
          on:input={clearServerErrors}
          placeholder={derivedName ?? ""}
          class="w-full rounded-lg bg-gray-800 px-3 py-2"
        />
        {#if shownNameError}
          <p data-testid="name-error" class="text-xs text-red-400">{shownNameError}</p>
        {/if}
      </div>
      {#if url && !urlError && effectiveName}
        <p class="flex items-center gap-2">
          <span data-testid="reserve-kind" class="rounded px-2 py-0.5 text-xs {KIND_CLASSES[reserveKind]}">
            {KIND_LABELS[reserveKind]}
          </span>
          {#if reserveKind === "update"}
            <span>既存の『{effectiveName}』を、入力したURL・refの内容で置き換えます</span>
          {:else}
            <span>『{effectiveName}』として新しく追加します</span>
          {/if}
        </p>
      {/if}
      <div class="flex justify-end">
        <button
          type="button"
          disabled={!canReserve}
          on:click={() => void reserveAddOrUpdate()}
          class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          予約に追加
        </button>
      </div>
    </section>

    <section class="space-y-3">
      <h2 class="text-base font-semibold">予約（未反映）</h2>
      {#if reflectError}
        <p data-testid="reflect-error" class="whitespace-pre-wrap text-red-400">{reflectError}</p>
      {/if}
      {#if reservations.length === 0}
        <p class="text-gray-400">予約はありません</p>
      {:else}
        <ul class="space-y-1">
          {#each reservations as r (r.name)}
            <li data-testid="reservation" class="flex items-center justify-between gap-4 rounded-lg bg-gray-800 px-3 py-2">
              <div class="flex min-w-0 items-center gap-2">
                <span class="rounded px-2 py-0.5 text-xs {KIND_CLASSES[r.kind]}">{KIND_LABELS[r.kind]}</span>
                <span class="font-medium">{r.name}</span>
                {#if r.url}
                  <span class="truncate text-xs text-gray-400">{r.url}{#if r.ref}（{r.ref}）{/if}</span>
                {/if}
              </div>
              <button
                type="button"
                on:click={() => void cancelReservation(r.name)}
                class="shrink-0 rounded-lg px-3 py-1 text-xs font-medium hover:bg-gray-700"
              >
                取消
              </button>
            </li>
          {/each}
        </ul>
      {/if}
      <p class="text-xs text-gray-400">
        予約の時点ではインスタンスに何も変更は加わりません。同じ名前への予約は1件にまとめ、後から積んだ予約で置き換えます。
      </p>
      <div class="flex justify-end gap-2">
        <button
          type="button"
          disabled={reservations.length === 0}
          on:click={() => void cancelAll()}
          class="rounded-lg bg-gray-700 px-4 py-2 text-sm font-medium hover:bg-gray-600 disabled:cursor-not-allowed disabled:opacity-50"
        >
          すべて取り消す
        </button>
        <button
          type="button"
          disabled={reservations.length === 0 || busy}
          on:click={() => {
            reflectError = null;
            confirmOpen = true;
          }}
          class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          反映
        </button>
      </div>
    </section>
  </div>
{/if}

{#if confirmOpen}
  <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={confirmTitleId}
      class="w-full max-w-md space-y-4 rounded-lg bg-gray-800 p-6 text-sm text-white shadow-xl"
    >
      <h2 id={confirmTitleId} class="text-lg font-semibold">反映の確認</h2>
      <p class="text-gray-400">{displayName}（{hostId}）</p>
      <ul class="space-y-1">
        {#each reservations as r (r.name)}
          <li class="flex items-center gap-2">
            <span class="rounded px-2 py-0.5 text-xs {KIND_CLASSES[r.kind]}">{KIND_LABELS[r.kind]}</span>
            <span>{r.name}</span>
          </li>
        {/each}
      </ul>
      {#if wasRunning}
        <p>
          このインスタンスは稼働中です。反映のためにいったん停止し、反映が成功したら再起動します。反映中はインスタンスにアクセスできません。
        </p>
      {:else}
        <p>このインスタンスは停止中です。反映が成功しても停止したままです。</p>
      {/if}
      <p class="text-gray-400">イメージのビルドを伴うため、数分〜十数分かかることがあります。</p>
      <div class="flex justify-end gap-2">
        <button
          type="button"
          on:click={() => (confirmOpen = false)}
          class="rounded-lg px-4 py-2 text-sm font-medium hover:bg-gray-700"
        >
          キャンセル
        </button>
        <button
          type="button"
          on:click={() => void startReflect(false)}
          class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium hover:bg-blue-500"
        >
          実行
        </button>
      </div>
    </div>
  </div>
{/if}

{#if residualBackup}
  <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={residualTitleId}
      class="w-full max-w-md space-y-4 rounded-lg bg-gray-800 p-6 text-sm text-white shadow-xl"
    >
      <h2 id={residualTitleId} class="text-lg font-semibold">前回のバックアップが残っています</h2>
      <dl class="space-y-2">
        <div class="flex justify-between gap-4">
          <dt class="text-gray-400">表示名</dt>
          <dd>{residualBackup.display_name}</dd>
        </div>
        <div class="flex justify-between gap-4">
          <dt class="text-gray-400">対象ホスト</dt>
          <dd>{residualBackup.host_id}</dd>
        </div>
        <div class="flex justify-between gap-4">
          <dt class="text-gray-400">作成日時</dt>
          <dd>{formatDate(residualBackup.created_at)}</dd>
        </div>
      </dl>
      <div class="flex justify-end gap-2">
        <button
          type="button"
          on:click={() => (residualBackup = null)}
          class="rounded-lg px-4 py-2 text-sm font-medium hover:bg-gray-700"
        >
          今回は反映しない
        </button>
        <button
          type="button"
          on:click={() => void startReflect(true)}
          class="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium hover:bg-red-500"
        >
          バックアップを削除して続行
        </button>
      </div>
    </div>
  </div>
{/if}
