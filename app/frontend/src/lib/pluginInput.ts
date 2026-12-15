// pluginInput.ts: プラグインの予約の入力値の検証（frontend用）
// 対応要件: OPB-REQ-F0810
//
// 1G-DESIGN-plugin-management.md 6.1節の規則。入力中にエラーを表示するための操作性の
// ためのものであり、防御には数えない（backend・agentで同じ規則を検証する）。各validate*は、
// 規則に合えばnull、合わなければ利用者向けの理由を返す。

export const URL_MAX_LENGTH = 512;

// JavaScriptの`$`は（mフラグ無しでは）文字列の末尾にのみ一致する
const URL_RE = /^https:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?\/[A-Za-z0-9._~/-]+$/;
const NAME_RE = /^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$/;
const REF_RE = /^[A-Za-z0-9_][A-Za-z0-9._/-]{0,99}$/;

export function validateUrl(value: string): string | null {
  if (!value) return "git URLを入力してください";
  if (value.length > URL_MAX_LENGTH) return `git URLは${URL_MAX_LENGTH}文字以内で入力してください`;
  if (!URL_RE.test(value)) return "git URLは https:// で始まる、記号を含まないURLを入力してください";
  return null;
}

export function validateName(value: string): string | null {
  if (!value) return "名前を入力してください";
  if (!NAME_RE.test(value)) {
    return "名前は英数字・_・-（先頭は英数字か_）の64文字以内で入力してください";
  }
  return null;
}

export function validateRef(value: string): string | null {
  if (!value) return "refを入力してください";
  if (!REF_RE.test(value) || value.includes("..")) {
    return "refは英数字・.・_・/・-（先頭は英数字か_、..を含まない）の100文字以内で入力してください";
  }
  return null;
}

/** URLの最後のパス要素から`.git`を除いた名前。決められなければnull */
export function deriveName(url: string): string | null {
  const trimmed = url.replace(/\/+$/, "");
  let last = trimmed.slice(trimmed.lastIndexOf("/") + 1);
  if (last.endsWith(".git")) last = last.slice(0, -".git".length);
  return validateName(last) === null ? last : null;
}
