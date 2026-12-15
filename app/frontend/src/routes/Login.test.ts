// Login の単体テスト
// 対応要件: OPB-REQ-F0306, OPB-REQ-F0309, OPB-REQ-F0401, OPB-REQ-F0408
import { render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it } from "vitest";
import Login from "./Login.svelte";

function setAppTitle(value: string | undefined): void {
  const win = window as unknown as { __OPBASE_APP_TITLE__?: string };
  if (value === undefined) {
    delete win.__OPBASE_APP_TITLE__;
  } else {
    win.__OPBASE_APP_TITLE__ = value;
  }
}

describe("Login", () => {
  afterEach(() => {
    setAppTitle(undefined);
  });

  it("OPB-REQ-F0408, 19-DESIGN-header-and-auth-events.md: アプリケーションタイトルが" +
    "設定されている場合、タイトルとして表示される", () => {
    setAppTitle("Redmine運用基盤(opbase)");
    render(Login);

    expect(screen.getByRole("heading")).toHaveTextContent("Redmine運用基盤(opbase)");
  });

  it("OPB-REQ-F0408, 19-DESIGN-header-and-auth-events.md: アプリケーションタイトルが" +
    "未設定の場合、タイトルの見出し自体を表示しない（旧ハードコード「opbase」は廃止）", () => {
    setAppTitle(undefined);
    render(Login);

    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });

  it("OPB-REQ-F0401: 入力欄の見出しはユーザー名・パスワードで、認証の方式を画面に示さない", () => {
    const { container } = render(Login);
    expect(screen.getByLabelText("ユーザー名")).toBeInTheDocument();
    expect(screen.getByLabelText("パスワード")).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/Linux|PAM/);
  });

  it("OPB-REQ-F0309: AUTH_INVALIDでは、資格情報誤り・ログイン不許可のどちらとも読めるメッセージを表示する", () => {
    render(Login, { errorCode: "AUTH_INVALID" });
    expect(screen.getByTestId("login-error")).toHaveTextContent(
      "ログインできませんでした。ユーザー名・パスワード、またはログインの許可を確認してください",
    );
  });

  it("OPB-REQ-F0306: AUTH_UNREACHABLEで認証先に到達できない旨のメッセージを表示する", () => {
    render(Login, { errorCode: "AUTH_UNREACHABLE" });
    expect(screen.getByText(/認証先に到達できません/)).toBeInTheDocument();
  });

  it("AUTH_INVALIDとAUTH_UNREACHABLEで異なるメッセージを表示する", () => {
    const { unmount } = render(Login, { errorCode: "AUTH_INVALID" });
    const invalidMessage = screen.getByTestId("login-error").textContent;
    unmount();

    render(Login, { errorCode: "AUTH_UNREACHABLE" });
    const unreachableMessage = screen.getByTestId("login-error").textContent;

    expect(invalidMessage).not.toEqual(unreachableMessage);
  });
});
