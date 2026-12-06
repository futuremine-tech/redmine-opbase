<script lang="ts">
  // LogoutButton.svelte: メニュー項目数に関わらず常設のログアウトUI
  // 対応要件: OPB-REQ-F0404
  import { logout } from "../../stores/session";

  async function handleClick(): Promise<void> {
    await logout();
  }
</script>

<button
  type="button"
  on:click={handleClick}
  class="rounded-lg bg-gray-700 px-4 py-2 text-sm font-medium text-white hover:bg-gray-600"
>
  ログアウト
</button>
