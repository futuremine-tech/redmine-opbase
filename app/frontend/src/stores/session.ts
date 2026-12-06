// stores/session.ts: セッション状態・base path解決・アプリケーションタイトル・
// セッション切断検知（19-DESIGN-header-and-auth-events.md参照）
// 対応要件: OPB-REQ-F0401〜OPB-REQ-F0404, OPB-REQ-F0014, OPB-REQ-F0307, OPB-REQ-F0409

import { writable } from "svelte/store";

export interface CurrentUser {
  username: string;
  authedBy: string; // OPB-REQ-F0307: 認証代行に使用したインスタンスの表示名
}

export const currentUser = writable<CurrentUser | null>(null);

export type LoginOutcome =
  | { status: "success" }
  | { status: "AUTH_INVALID" }
  | { status: "AUTH_UNREACHABLE" };

export function basePath(): string {
  const base = (window as unknown as { __OPBASE_BASE__?: string }).__OPBASE_BASE__;
  return base ?? "";
}

/** OPB-REQ-F0014: window.__OPBASE_APP_TITLE__（static.pyが注入）を読む。空文字はnull */
export function appTitle(): string | null {
  const title = (window as unknown as { __OPBASE_APP_TITLE__?: string }).__OPBASE_APP_TITLE__;
  return title ? title : null;
}

export async function login(username: string, password: string): Promise<LoginOutcome> {
  const response = await fetch(`${basePath()}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
    credentials: "include",
  });

  if (response.ok) {
    const body = (await response.json()) as { username: string; authed_by: string };
    currentUser.set({ username: body.username, authedBy: body.authed_by });
    return { status: "success" };
  }

  const body = await response.json().catch(() => ({}) as { error?: string });
  if (body.error === "AUTH_UNREACHABLE") {
    return { status: "AUTH_UNREACHABLE" };
  }
  return { status: "AUTH_INVALID" };
}

export async function logout(): Promise<void> {
  await fetch(`${basePath()}/api/auth/logout`, {
    method: "POST",
    credentials: "include",
  });
  currentUser.set(null);
}

/** 画面リロード時などに既存セッションを GET /api/auth/me で復元する */
export async function restoreSession(): Promise<void> {
  const response = await fetch(`${basePath()}/api/auth/me`, {
    credentials: "include",
  });
  if (!response.ok) {
    currentUser.set(null);
    return;
  }
  const body = (await response.json()) as { username: string; authed_by: string };
  currentUser.set({ username: body.username, authedBy: body.authed_by });
}

/** OPB-REQ-F0409: セッション切断検知時、ログイン画面へ戻し（currentUser=null、
 * App.svelteの既存分岐に委ねる）backendへ検知を通知する（イベント記録はbackend側で
 * 重複排除する、19-DESIGN-header-and-auth-events.md参照）。 */
export function notifySessionExpired(): void {
  currentUser.set(null);
  void fetch(`${basePath()}/api/auth/session-expired`, {
    method: "POST",
    credentials: "include",
  });
}
