// Header の単体テスト（新設）
// 対応要件: OPB-REQ-F0014, F0404, F0406, F0407
//
// Header.svelte（新設、19-DESIGN-header-and-auth-events.md参照。App.svelteにインラインで
// 書かれていた既存<header>要素の切り出し）の想定する仕様（STEP4実装の仕様）:
//   - 左側: appTitle()（stores/session.ts）が値を持つ場合のみ表示。無ければ何も表示しない
//   - 右側: currentUserストアが値を持つ場合のみ「ID: <username>」を
//     表示し、常にLogoutButtonを表示する

import { render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it } from "vitest";
import Header from "./Header.svelte";
import { currentUser } from "../../stores/session";

function setAppTitle(value: string | undefined): void {
  const win = window as unknown as { __OPBASE_APP_TITLE__?: string };
  if (value === undefined) {
    delete win.__OPBASE_APP_TITLE__;
  } else {
    win.__OPBASE_APP_TITLE__ = value;
  }
}

describe("Header", () => {
  afterEach(() => {
    setAppTitle(undefined);
    currentUser.set(null);
  });

  it("OPB-REQ-F0406: アプリケーションタイトルが設定されている場合、左側に表示される", () => {
    setAppTitle("Redmine運用基盤(opbase)");
    render(Header);

    expect(screen.getByText("Redmine運用基盤(opbase)")).toBeInTheDocument();
  });

  it("OPB-REQ-F0406: アプリケーションタイトルが未設定の場合、何も表示しない", () => {
    setAppTitle(undefined);
    render(Header);

    expect(screen.queryByText(/Redmine/)).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0407: currentUserが設定されている場合「ID: <ユーザー名>」を表示する", () => {
    currentUser.set({ username: "admin_user" });
    render(Header);

    expect(screen.getByText("ID: admin_user")).toBeInTheDocument();
  });

  it("OPB-REQ-F0407: 認証に使ったインスタンス名（authed by）は表示しない", () => {
    currentUser.set({ username: "admin_user" });
    const { container } = render(Header);

    expect(container.textContent).not.toMatch(/authed by/);
  });

  it("OPB-REQ-F0407: currentUserが未設定の場合、ユーザー名を表示しない", () => {
    currentUser.set(null);
    render(Header);

    expect(screen.queryByText(/ID:/)).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0404: LogoutButtonが常に表示される", () => {
    render(Header);

    expect(screen.getByRole("button", { name: "ログアウト" })).toBeInTheDocument();
  });
});
