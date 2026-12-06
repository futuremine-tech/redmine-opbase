<script lang="ts">
  // InstanceCreateForm.svelte: 新規インスタンス作成の入力フォーム、確認ダイアログの呼び出し
  // 対応要件: OPB-REQ-F0013, OPB-REQ-F0702, OPB-REQ-F0703, OPB-REQ-F0709
  //
  // 製品種別はRedmine/RedMicaのラジオボタンで選択し、既定でRedmineが選択された状態とする。
  // バージョンタグ選択はVersionTagPicker.svelteへ委譲する（2026-09-03全面改訂、
  // 17-DESIGN-version-selection-filter.md参照。従来の「すべての選択肢を表示」
  // トグル・製品ごとのバージョンしきい値トグルは廃止し、3段階コントロール・検索欄による
  // 絞り込みをVersionTagPicker内部へ移した。opbaseは常にlist-all.json相当を取得する
  // ため、カタログ取得APIに`all`パラメータは付与しない）。選択するとrepo:tagの
  // フルイメージ参照をbase_imageにセットする。
  //
  // 事前チェックNG（OPB-REQ-F0709）等でstart()がエラーを返した場合、その理由をこの
  // コンポーネント内にインライン表示する（ジョブが作られていないためprovisioningストアは
  // idleのままであり、進捗画面側では表現できないため）。

  import { onMount } from "svelte";
  import { basePath } from "../../stores/session";
  import { start, fetchOperations } from "../../stores/backgroundOperations";
  import VersionTagPicker, { type RepoGroup } from "./VersionTagPicker.svelte";
  import ConfirmDialog from "./ConfirmDialog.svelte";

  interface Host {
    host_id: string;
  }

  let hosts: Host[] = [];
  let catalogGroups: RepoGroup[] = [];

  let product: "redmine" | "redmica" = "redmine";

  let hostId = "";
  let relativeUrlRoot = "";
  let displayName = "";
  let description = "";
  let includeSolidqueuePlugin = false;
  let baseImage = "";

  let confirmOpen = false;
  let submitError: string | null = null;

  async function loadHosts(): Promise<void> {
    const response = await fetch(`${basePath()}/api/provisioning/hosts`, {
      credentials: "include",
    });
    hosts = response.ok ? ((await response.json()) as Host[]) : [];
  }

  async function loadCatalog(): Promise<void> {
    const query = new URLSearchParams({ product });
    const response = await fetch(`${basePath()}/api/provisioning/catalog?${query}`, {
      credentials: "include",
    });
    const body = response.ok ? ((await response.json()) as { groups: RepoGroup[] }) : { groups: [] };
    catalogGroups = body.groups ?? [];
  }

  onMount(() => {
    void loadHosts();
    void loadCatalog();
  });

  function handleProductChange(): void {
    baseImage = "";
    void loadCatalog();
  }

  function handleVersionSelect(repo: string, tag: string): void {
    baseImage = `${repo}:${tag}`;
  }

  function openConfirm(): void {
    submitError = null;
    confirmOpen = true;
  }

  async function handleConfirm(): Promise<void> {
    confirmOpen = false;
    const result = await start({
      host_id: hostId,
      product,
      base_image: baseImage,
      relative_url_root: relativeUrlRoot,
      include_solidqueue_plugin: includeSolidqueuePlugin,
      display_name: displayName,
      description: description || null,
    });
    if (typeof result.error === "string") {
      submitError = result.error;
      return;
    }
    // 実行成功直後、次の定期ポーリング（既定5秒）を待たずに進捗画面へ即座に反映させる
    // （2026-09-01追加、15-DESIGN-instance-provisioning.md参照）。
    void fetchOperations();
  }

  $: canSubmit = hostId !== "" && baseImage !== "" && relativeUrlRoot !== "" && displayName !== "";
</script>

<div class="mx-auto max-w-xl space-y-6 p-6 text-sm text-white">
  <h1 class="text-lg font-semibold">新規インスタンス作成</h1>

  <fieldset class="space-y-2">
    <legend class="text-gray-400">製品種別</legend>
    <label class="mr-4">
      <input
        type="radio"
        name="product"
        value="redmine"
        bind:group={product}
        on:change={handleProductChange}
      />
      Redmine
    </label>
    <label>
      <input
        type="radio"
        name="product"
        value="redmica"
        bind:group={product}
        on:change={handleProductChange}
      />
      RedMica
    </label>
  </fieldset>

  <div>
    <span class="mb-1 block text-gray-400">使用するイメージを選択</span>
    <VersionTagPicker groups={catalogGroups} selected={baseImage || null} onSelect={handleVersionSelect} />
    <p data-testid="selected-base-image" class="mt-1 text-base text-gray-400">{baseImage}</p>
  </div>

  <label class="block">
    <span class="mb-1 block text-gray-400">対象ホスト</span>
    <select bind:value={hostId} class="w-full rounded-lg border border-gray-600 bg-gray-900 px-3 py-2">
      <option value="" disabled>選択してください</option>
      {#each hosts as host (host.host_id)}
        <option value={host.host_id}>{host.host_id}</option>
      {/each}
    </select>
  </label>

  <label class="block">
    <span class="mb-1 block text-gray-400">公開パス（relative-url-root）</span>
    <input
      type="text"
      bind:value={relativeUrlRoot}
      placeholder="/redmine-foo"
      class="w-full rounded-lg border border-gray-600 bg-gray-900 px-3 py-2"
    />
  </label>

  <label class="block">
    <span class="mb-1 block text-gray-400">表示名</span>
    <input
      type="text"
      bind:value={displayName}
      class="w-full rounded-lg border border-gray-600 bg-gray-900 px-3 py-2"
    />
  </label>

  <label class="block">
    <span class="mb-1 block text-gray-400">説明（任意）</span>
    <textarea
      bind:value={description}
      class="w-full rounded-lg border border-gray-600 bg-gray-900 px-3 py-2"
    ></textarea>
  </label>

  <label class="block">
    <input type="checkbox" bind:checked={includeSolidqueuePlugin} />
    SolidQueueプラグインを含める
  </label>

  {#if submitError}
    <p role="alert" class="text-red-400">{submitError}</p>
  {/if}

  <div class="flex justify-end">
    <button
      type="button"
      disabled={!canSubmit}
      on:click={openConfirm}
      class="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-500 disabled:opacity-50"
    >
      作成開始
    </button>
  </div>

  <ConfirmDialog
    open={confirmOpen}
    summary={{
      display_name: displayName,
      host_id: hostId,
      product,
      base_image: baseImage,
      relative_url_root: relativeUrlRoot,
    }}
    onConfirm={handleConfirm}
    onCancel={() => (confirmOpen = false)}
  />
</div>
