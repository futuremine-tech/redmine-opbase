<script lang="ts">
  // VersionTagPicker.svelte: バージョンタグ選択専用の3段階チップピッカー
  // 対応要件: OPB-REQ-F0013（2026-09-03全面改訂、VersionTagCombobox.svelteを置き換え）
  // 17-DESIGN-version-selection-filter.md参照。
  //
  // 呼び出し元（InstanceCreateForm.svelte、image_catalog.load）が既に確定させた
  // has_latest/semver_tags/nonsemver_tags（各降順ソート済み）をそのまま受け取り、
  // 本コンポーネント自身はソートを行わない。3段階（比較的新しい/全セマンティック/
  // OS別タグも含む）・検索欄による絞り込みのみをこのコンポーネント内で行う。
  //
  // selectedはcontrolled（親のbaseImageをそのまま渡す）。製品切り替え時の選択解除は
  // 親側がselectedをnullに戻すだけでよく、本コンポーネント自身は選択状態を持たない。

  export interface RepoGroup {
    repo: string;
    has_latest: boolean;
    semver_tags: string[];
    nonsemver_tags: string[];
  }

  export let groups: RepoGroup[] = [];
  export let selected: string | null = null;
  export let onSelect: (repo: string, tag: string) => void = () => {};

  const STAGE_LABELS = ["比較的新しい", "全セマンティック（X.X.X）", "OS別タグも含む"] as const;
  const STAGE_CAP = [5, 10, 10];

  let stage: 0 | 1 | 2 = 0;
  let query = "";

  function poolForStage(group: RepoGroup, stage: 0 | 1 | 2): string[] {
    return stage <= 1 ? group.semver_tags : [...group.semver_tags, ...group.nonsemver_tags];
  }

  function repoTooltip(repo: string): string {
    if (repo === "library/redmine" || repo === "redmica/redmica") return "公式イメージです";
    if (repo === "futuremine/redmine" || repo === "futuremine/redmica")
      return "OSのセキュリティパッチ、必要に応じてpandocの同梱などを実施しています";
    return "";
  }

  interface Candidates {
    list: string[];
    overflow: number;
    empty: boolean;
  }

  function resolveCandidates(group: RepoGroup, stage: 0 | 1 | 2, query: string): Candidates {
    const pool = poolForStage(group, stage);
    const needle = query.trim().toLowerCase();
    if (needle) {
      const list = pool.filter((t) => t.toLowerCase().includes(needle));
      return { list, overflow: 0, empty: list.length === 0 };
    }
    const cap = STAGE_CAP[stage];
    return { list: pool.slice(0, cap), overflow: Math.max(0, pool.length - cap), empty: false };
  }

  $: candidatesByGroup = groups.map((group) => ({
    group,
    ...resolveCandidates(group, stage, query),
  }));
</script>

<div class="space-y-3">
  <div
    class="relative grid h-10 grid-cols-3 rounded-full border border-gray-700 bg-gray-800 p-1"
  >
    <div
      class="pointer-events-none absolute inset-y-1 left-1 w-[calc(33.333%-0.2rem)] rounded-full bg-blue-600 transition-transform"
      style="transform: translateX({stage * 100}%)"
    ></div>
    {#each STAGE_LABELS as label, i}
      <button
        type="button"
        aria-pressed={stage === i}
        on:click={() => (stage = i as 0 | 1 | 2)}
        class="relative z-10 rounded-full text-xs font-semibold {stage === i
          ? 'text-white'
          : 'text-gray-400'}"
      >
        {label}
      </button>
    {/each}
  </div>

  <input
    type="text"
    aria-label="候補を絞り込む"
    placeholder="部分一致で絞り込み（例: 7.0）※現在の段階が対象とする候補の中から検索します"
    bind:value={query}
    class="w-full rounded-lg border border-gray-600 bg-gray-900 px-3 py-2 text-sm text-white placeholder:text-gray-600"
  />

  <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
    {#each candidatesByGroup as { group, list, overflow, empty } (group.repo)}
      <div
        role="group"
        aria-label={group.repo}
        title={repoTooltip(group.repo)}
        class="rounded-lg border border-gray-700 bg-gray-900/60 p-3"
      >
        <div class="mb-2 flex items-baseline justify-between gap-2">
          <span
            class="cursor-help font-mono text-xs font-semibold text-gray-200 underline decoration-dotted decoration-gray-600 underline-offset-2"
          >{group.repo}</span>
        </div>
        <div class="flex flex-wrap gap-1.5">
          {#if group.has_latest}
            <button
              type="button"
              aria-pressed={selected === `${group.repo}:latest`}
              on:click={() => onSelect(group.repo, "latest")}
              class="rounded-md border px-2.5 py-1 font-mono text-xs font-bold {selected ===
              `${group.repo}:latest`
                ? 'border-blue-500 bg-blue-600 text-white'
                : 'border-gray-600 bg-gray-800 text-gray-100 hover:border-gray-400'}"
            >latest</button>
          {/if}
          {#each list as tag (tag)}
            <button
              type="button"
              aria-pressed={selected === `${group.repo}:${tag}`}
              on:click={() => onSelect(group.repo, tag)}
              class="rounded-md border px-2.5 py-1 font-mono text-xs {selected ===
              `${group.repo}:${tag}`
                ? 'border-blue-500 bg-blue-600 text-white'
                : 'border-gray-600 bg-gray-800 text-gray-100 hover:border-gray-400'}"
            >{tag}</button>
          {/each}
          {#if overflow > 0}
            <span class="rounded-md border border-dashed border-gray-600 px-2.5 py-1 font-mono text-xs text-gray-500">
              +{overflow}件（検索で絞り込めます）
            </span>
          {/if}
          {#if empty}
            <span class="rounded-md border border-dashed border-gray-700 px-2.5 py-1 text-xs italic text-gray-500">
              一致する候補がありません
            </span>
          {/if}
        </div>
      </div>
    {/each}
  </div>
</div>
