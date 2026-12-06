// stores/session.ts の単体テスト（新設）
// 対応要件: OPB-REQ-F0014, F0307, F0409
//
// 19-DESIGN-header-and-auth-events.md参照。session.tsに対する初のテストファイル
// （既存のbasePath()等は他ファイルからvi.mock対象としてのみ間接的に使われてきたため、
// 今回追加する仕様のみを対象とする）:
//   - `appTitle(): string | null`: window.__OPBASE_APP_TITLE__を読む。空文字/未定義はnull
//   - `login()`/`restoreSession()`: レスポンスのauthed_byをcurrentUser.authedByへ反映する
//   - `notifySessionExpired(): void`: currentUserをnullにし、POST /api/auth/session-expired
//     を1回呼ぶ（fire-and-forget）

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { get } from "svelte/store";
import {
  appTitle,
  currentUser,
  login,
  notifySessionExpired,
  restoreSession,
} from "./session";

function setAppTitle(value: string | undefined): void {
  const win = window as unknown as { __OPBASE_APP_TITLE__?: string };
  if (value === undefined) {
    delete win.__OPBASE_APP_TITLE__;
  } else {
    win.__OPBASE_APP_TITLE__ = value;
  }
}

describe("stores/session", () => {
  beforeEach(() => {
    currentUser.set(null);
  });

  afterEach(() => {
    setAppTitle(undefined);
    vi.unstubAllGlobals();
  });

  describe("appTitle", () => {
    it("OPB-REQ-F0014: window.__OPBASE_APP_TITLE__が設定されている場合その値を返す", () => {
      setAppTitle("Redmine運用基盤(opbase)");
      expect(appTitle()).toBe("Redmine運用基盤(opbase)");
    });

    it("OPB-REQ-F0014: 空文字の場合nullを返す（未設定時はアプリ側で表示しない）", () => {
      setAppTitle("");
      expect(appTitle()).toBeNull();
    });

    it("OPB-REQ-F0014: window.__OPBASE_APP_TITLE__自体が未定義の場合nullを返す", () => {
      setAppTitle(undefined);
      expect(appTitle()).toBeNull();
    });
  });

  describe("login", () => {
    it("OPB-REQ-F0307: 成功時、レスポンスのauthed_byがcurrentUser.authedByへ反映される", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue({
          ok: true,
          json: async () => ({ username: "admin_user", authed_by: "本番Redmine" }),
        }),
      );

      const result = await login("admin_user", "password");

      expect(result.status).toBe("success");
      expect(get(currentUser)).toEqual({ username: "admin_user", authedBy: "本番Redmine" });
    });
  });

  describe("restoreSession", () => {
    it("OPB-REQ-F0307: 成功時、レスポンスのauthed_byがcurrentUser.authedByへ反映される", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue({
          ok: true,
          json: async () => ({ username: "admin_user", source: "primary", authed_by: "本番Redmine" }),
        }),
      );

      await restoreSession();

      expect(get(currentUser)).toEqual({ username: "admin_user", authedBy: "本番Redmine" });
    });

    it("失敗時はcurrentUserをnullにする（既存挙動の回帰確認）", async () => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
      currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });

      await restoreSession();

      expect(get(currentUser)).toBeNull();
    });
  });

  describe("notifySessionExpired", () => {
    it("OPB-REQ-F0409: currentUserをnullにし、POST /api/auth/session-expiredを呼ぶ", () => {
      const fetchMock = vi.fn().mockResolvedValue({ ok: true });
      vi.stubGlobal("fetch", fetchMock);
      currentUser.set({ username: "admin_user", authedBy: "本番Redmine" });

      notifySessionExpired();

      expect(get(currentUser)).toBeNull();
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/auth/session-expired"),
        expect.objectContaining({ method: "POST", credentials: "include" }),
      );
    });
  });
});
