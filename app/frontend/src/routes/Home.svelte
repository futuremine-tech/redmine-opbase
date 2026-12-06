<script lang="ts">
  // Home.svelte: window.__OPBASE_BASE__ を反映したiframe srcを組み立てて /grafana/... へ埋め込む
  // 下段にはインスタンス一覧（OPB-REQ-F0503）を独立してスクロール可能な形で表示する
  // 拡張（OPB-REQ-F0509〜F0511）: hostSelectionストアが非nullのとき、iframe srcへ
  // `&var-host={host}`を付加し、InstanceListへも`host` propとして渡す。nullのとき
  // （Home、絞り込みなし）は既存の挙動を維持する。
  // イベント監視パネル追加（OPB-REQ-F0512〜F0521）: 既存InstanceListの下にEventPanelを追加し、
  // 同じhost値を渡す（14-DESIGN-event-monitoring.md「イベント監視パネルの表示・ソート・
  // フィルタ・自動更新」）。
  // 対応要件: OPB-REQ-F0403, OPB-REQ-F0501〜OPB-REQ-F0503, OPB-REQ-F0509〜F0511, OPB-REQ-F0512〜F0521
  import { onDestroy, onMount } from "svelte";
  import { basePath } from "../stores/session";
  import { startPolling, stopPolling } from "../stores/targets";
  import { startPolling as startEventPolling, stopPolling as stopEventPolling } from "../stores/events";
  import { hostSelection } from "../stores/hostSelection";
  import InstanceList from "../lib/components/InstanceList.svelte";
  import EventPanel from "../lib/components/EventPanel.svelte";

  // ?kiosk でGrafana自体のトップナビ・サイドナビを非表示にし、パネルのみを埋め込む
  $: dashboardSrc = `${basePath()}/grafana/d/host-metrics?kiosk${
    $hostSelection !== null ? `&var-host=${$hostSelection}` : ""
  }`;

  onMount(() => {
    startPolling();
    startEventPolling();
  });
  onDestroy(() => {
    stopPolling();
    stopEventPolling();
  });
</script>

<div class="flex h-full flex-col">
  {#if $hostSelection !== null}
    <p
      data-testid="selected-host-label"
      class="border-b border-gray-700 bg-gray-900 px-4 py-2 text-sm font-medium text-gray-300"
    >
      ホスト: {$hostSelection}
    </p>
  {/if}
  <!-- Grafanaダッシュボードは3パネル1行（gridPos h=8）の固定レイアウトのため、
       viewport比率(h-*/*)ではなく実際のパネル高さに合わせた固定値で確保する。
       比率指定だとGrafana側の余白が下段との間に不自然な空白として残るため
       （実機確認で判明）。 -->
  <iframe title="host-metrics-dashboard" src={dashboardSrc} class="h-80 w-full border-0 shrink-0"
  ></iframe>
  <!-- InstanceListは登録インスタンス数分だけの高さ（上限max-h-64、超過時はスクロール）に
       可変化し、その直後からEventPanel（flex-1）が残りの高さを埋める（2026-08-26改訂、
       ユーザー指摘: 固定高h-64のままだと登録数が少ない環境では依然として余白が残るため）。
       h-64ではなくmax-h-64にすることで、InstanceList自身のh-full（=100%）はCSS上
       「親の高さが明示されていない」ため実質autoとして解決され、内容量に応じて自然に
       縮む（多い場合はこのラッパー自身のoverflow-y-autoでスクロールする）。 -->
  <div class="max-h-64 shrink-0 overflow-y-auto border-t border-gray-700">
    <InstanceList host={$hostSelection} />
  </div>
  <div class="flex-1 overflow-hidden border-t border-gray-700">
    <EventPanel host={$hostSelection} />
  </div>
</div>
