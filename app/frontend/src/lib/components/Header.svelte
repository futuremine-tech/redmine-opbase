<script lang="ts">
  // Header.svelte: ログイン後画面のヘッダ領域（新設、19-DESIGN-header-and-auth-events.md
  // 参照。App.svelteにインラインで書かれていた既存<header>要素の切り出し）
  // 対応要件: OPB-REQ-F0014, F0404, F0406, F0407
  //
  // 左側: アプリケーションタイトル文字列（appTitle()）が設定されている場合のみ表示。
  // 右側: currentUserが設定されている場合のみ「ID: <ユーザー名> authed by <表示名>」を
  // 表示し、常にLogoutButtonを表示する。

  import { appTitle, currentUser } from "../../stores/session";
  import LogoutButton from "./LogoutButton.svelte";
</script>

<header
  class="flex shrink-0 items-center justify-between border-b border-gray-700 bg-gray-900 px-4 py-2"
>
  <div>
    {#if appTitle()}
      <span class="text-sm font-semibold text-white">{appTitle()}</span>
    {/if}
  </div>
  <div class="flex items-center gap-4">
    {#if $currentUser}
      <span class="text-sm text-gray-300">
        ID: {$currentUser.username} authed by {$currentUser.authedBy}
      </span>
    {/if}
    <LogoutButton />
  </div>
</header>
