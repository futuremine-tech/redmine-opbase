<script lang="ts">
  // InstanceList.svelte: targets storeの内容を1行1インスタンスで一覧表示する
  // 一覧部分のみ独立してスクロール可能とする（上段メトリクスカードはスクロールしない）
  // 対応要件: OPB-REQ-F0503, OPB-REQ-F0504, OPB-REQ-F0506, OPB-REQ-F0510
  //
  // hostプロップ（新設、OPB-REQ-F0510）: 非nullの場合、targetsストアの内容をhost_id===hostで
  // 絞り込んでから描画する。既定null（未指定）の場合は従来通り全件描画する。
  //
  // 列構成（ユーザー指示による並び替え、2026-08-21確定。同日中に再度、所在・ホスト・パスを
  // バージョン・イメージ名より前へ移動する形で再調整。2026-08-26、イベントパネルの
  // フィルタ/列見出し「インスタンス」表記と統一するため、表示名列に見出し「インスタンス」を追加。
  // 2026-09-01、`locality`廃止に伴い「所在」列を削除、16-DESIGN-locality-removal.md参照）:
  //   ロゴ(タイトル無し) / 表示名(見出し「インスタンス」) / ホスト / パス(NEW) /
  //   バージョン / イメージ名(旧称: 稼働イメージ名) / 説明 / サービス / コンテナ稼働 / 詳細
  import { targets } from "../../stores/targets";
  import { currentView } from "../../stores/currentView";
  import { selectedTarget } from "../../stores/selectedTarget";
  import redmineLogo from "../assets/redmine-logo.png";
  import redmicaLogo from "../assets/redmica-logo.png";

  export let host: string | null = null;

  $: visibleTargets = host === null ? $targets : $targets.filter((target) => target.host_id === host);

  // コンテナ稼働状態は3値（正常/停止/不明）で表示する。
  // enrichment未完了・opbase-agent未接続などでrdcのruntime.stateが"unknown"の間は、
  // 「停止」ではなく「不明」（未確認）として区別する。実際に停止していることが分かって
  // いる"stopped"のみ「停止」として扱う。
  const runtimeStateDisplay: Record<
    "running" | "stopped" | "unknown",
    { label: string; state: "normal" | "abnormal" | "unknown"; textClass: string }
  > = {
    running: { label: "正常", state: "normal", textClass: "text-green-400" },
    stopped: { label: "停止", state: "abnormal", textClass: "text-red-400" },
    unknown: { label: "不明", state: "unknown", textClass: "text-gray-400" },
  };

  // サービス状態（blackbox_exporterによるHTTPプローブ結果、OPB-REQ-F0506）。
  const serviceStateDisplay: Record<
    "normal" | "abnormal" | "unknown",
    { label: string; textClass: string }
  > = {
    normal: { label: "正常", textClass: "text-green-400" },
    abnormal: { label: "異常", textClass: "text-red-400" },
    unknown: { label: "不明", textClass: "text-gray-400" },
  };

  // コンテナ稼働が「停止」と確認されている場合は、service_stateの値によらず表示上「異常」に
  // 上書きする（2026-08-23追加、OPB-REQ-F0503/F0506。停止していることが確認できている
  // コンテナの上でRedmineが応答しているとは考えにくいため。「不明」の場合は上書きしない）。
  // service_state自体（$targetsストアが保持する値）は書き換えず、表示専用の派生値として
  // 都度計算する。
  function effectiveServiceState(target: {
    runtime_state: "running" | "stopped" | "unknown";
    service_state: "normal" | "abnormal" | "unknown";
  }): "normal" | "abnormal" | "unknown" {
    if (target.runtime_state === "stopped") return "abnormal";
    return target.service_state;
  }

  // productに対応する実画像が無い場合（未確定・不明な値）は、頭文字によるテキスト
  // プレースホルダーで代替する。
  function logoLabel(product: "redmine" | "redmica" | null | string): string {
    return product ? product.charAt(0).toUpperCase() : "?";
  }

  function logoSrc(product: "redmine" | "redmica" | null | string): string | null {
    if (product === "redmine") return redmineLogo;
    if (product === "redmica") return redmicaLogo;
    return null;
  }

  // 実画像は透過背景のため、既存のダークテーマの背景色だと透けて見えて見づらい。
  // 実画像のときは背景を白にし、テキストプレースホルダーのときは従来のダーク配色を保つ。
  function logoBgClass(product: "redmine" | "redmica" | null | string): string {
    return logoSrc(product) ? "bg-white" : "bg-gray-700 hover:bg-gray-600";
  }

  // 起動時刻を「YYYY/MM/DD HH:MM ～」形式に整形する（ユーザー指示、2026-08-21）。
  function formatStartedAt(iso: string): string {
    const d = new Date(iso);
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mi = String(d.getMinutes()).padStart(2, "0");
    return `${yyyy}/${mm}/${dd} ${hh}:${mi} ～`;
  }

  // 「パス」列: urlのpath部分のみを表示する（ホスト名・ポート・クエリ文字列は含まない）。
  function urlPath(url: string): string {
    try {
      return new URL(url).pathname;
    } catch {
      return url;
    }
  }

  function goToDetail(id: string): void {
    selectedTarget.set(id);
    currentView.set("instanceDetail");
  }

  function openInstance(url: string): void {
    window.open(url, "_blank");
  }
</script>

<div data-testid="instance-list-scroll" class="h-full overflow-y-auto">
  <table class="w-full text-left text-sm text-gray-300">
    <thead class="sticky top-0 bg-gray-900 text-xs uppercase text-gray-400">
      <tr>
        <th class="px-3 py-2"></th>
        <th class="px-3 py-2">インスタンス</th>
        <th class="px-3 py-2">ホスト</th>
        <th class="px-3 py-2">パス</th>
        <th class="px-3 py-2">ベースイメージ</th>
        <th class="px-3 py-2">バージョン</th>
        <th class="px-3 py-2">イメージ名</th>
        <th class="min-w-[16rem] px-3 py-2">説明</th>
        <th class="px-3 py-2">サービス</th>
        <th class="px-3 py-2">コンテナ稼働</th>
        <th class="px-3 py-2">詳細</th>
      </tr>
    </thead>
    <tbody>
      {#each visibleTargets as target (target.id)}
        <tr data-testid="instance-row" class="border-b border-gray-700">
          <td class="px-3 py-2">
            <button
              type="button"
              data-testid="instance-logo"
              on:click={() => openInstance(target.url)}
              class="flex h-8 w-8 items-center justify-center rounded-full text-xs
                font-bold text-white {logoBgClass(target.product)}"
            >
              {#if logoSrc(target.product)}
                <img
                  src={logoSrc(target.product)}
                  alt={target.product ?? ""}
                  class="-mt-0.5 h-6 w-6 object-contain"
                />
              {:else}
                {logoLabel(target.product)}
              {/if}
            </button>
          </td>
          <td class="px-3 py-2">{target.display_name}</td>
          <td class="px-3 py-2">{target.host_id}</td>
          <td data-testid="path-cell" class="px-3 py-2">{urlPath(target.url)}</td>
          <td data-testid="base-image-cell" class="px-3 py-2">{target.target_image_tag ?? "確認中"}</td>
          <td class="px-3 py-2">{target.redmine_version ?? "確認中"}</td>
          <td class="px-3 py-2">{target.image ?? "確認中"}</td>
          <td data-testid="description-cell" class="min-w-[16rem] px-3 py-2">
            {target.description ?? ""}
          </td>
          <td class="px-3 py-2">
            <span
              data-testid="service-state"
              data-state={effectiveServiceState(target)}
              class={serviceStateDisplay[effectiveServiceState(target)].textClass}
            >
              {serviceStateDisplay[effectiveServiceState(target)].label}
            </span>
          </td>
          <td class="px-3 py-2">
            <span
              data-testid="runtime-state"
              data-state={runtimeStateDisplay[target.runtime_state].state}
              class={runtimeStateDisplay[target.runtime_state].textClass}
            >
              {runtimeStateDisplay[target.runtime_state].label}
            </span>
            {#if target.runtime_state === "running" && target.started_at}
              <span data-testid="started-at" class="ml-2 text-xs text-gray-400">
                {formatStartedAt(target.started_at)}
              </span>
            {/if}
          </td>
          <td class="px-3 py-2">
            <button
              type="button"
              on:click={() => goToDetail(target.id)}
              class="rounded-lg bg-gray-700 px-3 py-1 text-xs font-medium text-white
                hover:bg-gray-600"
            >
              詳細
            </button>
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>
