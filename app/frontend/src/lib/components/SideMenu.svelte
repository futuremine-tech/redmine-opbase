<script lang="ts">
  // SideMenu.svelte: menuItems配列の順序どおりに描画する（ロジックを持たない）
  // 拡張（OPB-REQ-F0508）: targets storeのhost_idのユニーク値から「ホスト」ラベル配下に
  // 選択可能なホスト一覧を末尾へ動的に追加する。旧来の「登録済みインスタンスへの
  // ショートカット」（OPB-REQ-F0505）は廃止済み。
  // 対応要件: OPB-REQ-F0405, OPB-REQ-F0508〜F0511
  import type { MenuItem } from "../menu.config";
  import { basePath } from "../../stores/session";
  import { targets } from "../../stores/targets";
  import { hostSelection } from "../../stores/hostSelection";
  import { currentView } from "../../stores/currentView";

  export let items: MenuItem[] = [];

  // item.path はアプリ内の論理パスであり、そのままhrefに使うとOPBASE_RELATIVE_URL_ROOT配下
  // から外れドメインルート（Apache等の別コンテンツ）へ遷移してしまう。basePath()で必ず
  // アプリのマウント位置を前置する（実機確認で判明）。
  function toHref(path: string): string {
    return `${basePath()}${path}`;
  }

  // 静的メニュー項目（現状Homeのみ）押下時は、ホスト選択状態をリセットする（OPB-REQ-F0511）。
  function resetHostSelection(): void {
    hostSelection.set(null);
  }

  // ホスト押下時はcurrentViewも"home"へ戻す（バグ修正、実機確認で判明）。App.svelteは
  // currentViewのみでHome/InstanceCreateを出し分けているため、新規作成画面表示中に
  // ホストを押下してもcurrentViewを更新しないと画面が切り替わらなかった。
  function selectHost(hostId: string): void {
    hostSelection.set(hostId);
    currentView.set("home");
  }

  $: hostIds = [...new Set($targets.map((target) => target.host_id))];

  // インスタンス作成機能（OPB-REQ-F0701）: 「新規作成」は実URL遷移を伴わないローカルな
  // 画面切り替えのため、ホスト一覧項目と同じ方針で<a href>ではなく<button>にする。
  function openInstanceCreate(): void {
    currentView.set("instanceCreate");
    // ホスト選択中に押下した場合、選択していたホストのボタンがハイライトされたまま
    // 残ってしまうため、resetHostSelection()と同様にリセットする（バグ修正、実機確認で判明）。
    hostSelection.set(null);
  }

  // 選択中の視認性（2026-08-23追加、実機確認でのユーザー指摘）: 現在選択中の項目へ
  // aria-current="true"を付与し、背景色でも強調する。「Home」はitem.id==="home"かつ
  // hostSelectionがnullかつ$currentViewが"home"のときのみ現在地として扱う
  // （2026-09-01修正: 従来$currentViewを見ておらず、新規作成画面を表示中でも
  // hostSelectionがnullのままのため「Home」が光り続け、逆に「新規作成」自体には
  // ハイライトが一切無かったバグを解消。実機確認で判明、design_log参照）。
  //
  // 回帰の経緯: 当初この判定を`isCurrent(itemId)`という関数呼び出しにしていたが、
  // Svelteのコンパイラはテンプレート式の依存関係を静的解析するため、関数呼び出しの
  // 内部で参照している`$hostSelection`への依存を検出できず、hostSelectionが変化しても
  // Home側の表示が更新されない不具合が発生した（実機確認で判明）。ホストボタン側は
  // `$hostSelection === hostId`をテンプレートに直接書いていたため問題なかった。
  // 同様に、この判定もテンプレートへ直接インライン化する。
</script>

<nav
  aria-label="side-menu"
  class="flex w-56 shrink-0 flex-col gap-1 border-r border-gray-700 bg-gray-900 p-4"
>
  {#each items as item (item.id)}
    <a
      href={toHref(item.path)}
      on:click={resetHostSelection}
      aria-current={item.id === "home" && $hostSelection === null && $currentView === "home"
        ? "true"
        : undefined}
      class="rounded-lg px-3 py-2 text-sm font-medium text-white hover:bg-gray-700
        {item.id === 'home' && $hostSelection === null && $currentView === 'home' ? 'bg-gray-700' : ''}"
    >
      {item.label}
    </a>
  {/each}
  <p class="mt-2 px-3 text-xs font-semibold uppercase tracking-wide text-gray-500">ホスト</p>
  {#each hostIds as hostId (hostId)}
    <button
      type="button"
      on:click={() => selectHost(hostId)}
      aria-current={$hostSelection === hostId ? "true" : undefined}
      class="rounded-lg px-3 py-2 text-left text-sm font-medium text-white hover:bg-gray-700
        {$hostSelection === hostId ? 'bg-gray-700' : ''}"
    >
      {hostId}
    </button>
  {/each}
  <p class="mt-4 px-3 text-xs font-semibold uppercase tracking-wide text-gray-500">操作</p>
  <button
    type="button"
    on:click={openInstanceCreate}
    aria-current={$currentView === "instanceCreate" ? "true" : undefined}
    class="rounded-lg px-3 py-2 text-left text-sm font-medium text-white hover:bg-gray-700
      {$currentView === 'instanceCreate' ? 'bg-gray-700' : ''}"
  >
    新規作成
  </button>
</nav>
