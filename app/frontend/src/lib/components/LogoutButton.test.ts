// LogoutButton の単体テスト
// 対応要件: OPB-REQ-F0404
import { render, screen } from "@testing-library/svelte";
import { describe, expect, it } from "vitest";
import LogoutButton from "./LogoutButton.svelte";

describe("LogoutButton", () => {
  it("OPB-REQ-F0404: メニュー項目数に関わらず常に表示される", () => {
    render(LogoutButton);
    expect(screen.getByRole("button", { name: "ログアウト" })).toBeInTheDocument();
  });
});
