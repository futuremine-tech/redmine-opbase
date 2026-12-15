<script lang="ts">
  // Login.svelte: AUTH_UNREACHABLE と AUTH_INVALID で異なるメッセージを表示する
  // 対応要件: OPB-REQ-F0401, OPB-REQ-F0306, OPB-REQ-F0309, OPB-REQ-F0408
  // AUTH_INVALIDは、資格情報の誤りとログインの不許可（許可グループ外等）を区別しない
  import { appTitle, login } from "../stores/session";

  export let errorCode: "AUTH_INVALID" | "AUTH_UNREACHABLE" | null = null;

  let username = "";
  let password = "";

  const messages: Record<"AUTH_INVALID" | "AUTH_UNREACHABLE", string> = {
    AUTH_INVALID:
      "ログインできませんでした。ユーザー名・パスワード、またはログインの許可を確認してください",
    AUTH_UNREACHABLE: "認証先に到達できません。しばらくしてから再度お試しください",
  };

  async function handleSubmit(): Promise<void> {
    const result = await login(username, password);
    if (result.status !== "success") {
      errorCode = result.status;
    }
  }
</script>

<div class="flex h-screen items-center justify-center bg-gray-900">
  <div class="w-full max-w-md rounded-xl border border-gray-700 bg-gray-800 p-8 shadow-lg">
    {#if appTitle()}
      <h1 class="mb-6 text-center text-xl font-semibold text-white">{appTitle()}</h1>
    {/if}

    <form on:submit|preventDefault={handleSubmit} class="space-y-4">
      <div class="flex flex-col gap-4">
        <label class="block">
          <span class="mb-1 block text-sm font-medium text-gray-300">ユーザー名</span>
          <input
            type="text"
            bind:value={username}
            autocomplete="username"
            class="w-full rounded-lg border border-gray-600 bg-gray-700 px-3 py-2 text-white
              placeholder-gray-400 focus:border-blue-500 focus:outline-none focus:ring-1
              focus:ring-blue-500"
          />
        </label>
        <label class="block">
          <span class="mb-1 block text-sm font-medium text-gray-300">パスワード</span>
          <input
            type="password"
            bind:value={password}
            autocomplete="current-password"
            class="w-full rounded-lg border border-gray-600 bg-gray-700 px-3 py-2 text-white
              placeholder-gray-400 focus:border-blue-500 focus:outline-none focus:ring-1
              focus:ring-blue-500"
          />
        </label>
      </div>

      <button
        type="submit"
        class="w-full rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white
          hover:bg-blue-700"
      >
        ログイン
      </button>

      {#if errorCode}
        <p data-testid="login-error" class="text-center text-sm text-red-400">
          {messages[errorCode]}
        </p>
      {/if}
    </form>
  </div>
</div>
