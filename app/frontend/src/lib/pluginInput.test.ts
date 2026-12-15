// pluginInput の単体テスト
// 対応要件: OPB-REQ-F0810
//
// 1G-DESIGN-plugin-management.md 6.1節の規則を、backend・agentと同じ入力例の表
// （app/backend/tests/fixtures/plugin_input_cases.json）で確認する。

import { describe, expect, it } from "vitest";
import cases from "../../../backend/tests/fixtures/plugin_input_cases.json";
import { URL_MAX_LENGTH, deriveName, validateName, validateRef, validateUrl } from "./pluginInput";

describe("pluginInput", () => {
  it.each(cases.url.valid)("OPB-REQ-F0810 正常系: URL %s を受け付ける", (value) => {
    expect(validateUrl(value)).toBeNull();
  });

  it.each(cases.url.invalid)("OPB-REQ-F0810 異常系: URL %j を拒否する", (value) => {
    expect(typeof validateUrl(value)).toBe("string");
  });

  it("OPB-REQ-F0810 境界値: URLは512文字まで", () => {
    const prefix = "https://example.com/";
    const atLimit = prefix + "a".repeat(URL_MAX_LENGTH - prefix.length);
    expect(validateUrl(atLimit)).toBeNull();
    expect(typeof validateUrl(atLimit + "a")).toBe("string");
  });

  it.each(cases.name.valid)("OPB-REQ-F0810 正常系: 名前 %s を受け付ける", (value) => {
    expect(validateName(value)).toBeNull();
  });

  it.each(cases.name.invalid)("OPB-REQ-F0810 異常系: 名前 %j を拒否する", (value) => {
    expect(typeof validateName(value)).toBe("string");
  });

  it("OPB-REQ-F0810 境界値: 名前は64文字まで", () => {
    expect(validateName("a".repeat(64))).toBeNull();
    expect(typeof validateName("a".repeat(65))).toBe("string");
  });

  it.each(cases.ref.valid)("OPB-REQ-F0810 正常系: ref %s を受け付ける", (value) => {
    expect(validateRef(value)).toBeNull();
  });

  it.each(cases.ref.invalid)("OPB-REQ-F0810 異常系: ref %j を拒否する", (value) => {
    expect(typeof validateRef(value)).toBe("string");
  });

  it("OPB-REQ-F0810 境界値: refは100文字まで", () => {
    expect(validateRef("a".repeat(100))).toBeNull();
    expect(typeof validateRef("a".repeat(101))).toBe("string");
  });

  it.each(cases.derive_name as [string, string | null][])(
    "OPB-REQ-F0810: %s から名前 %s を決める",
    (url, expected) => {
      expect(deriveName(url)).toBe(expected);
    },
  );
});
