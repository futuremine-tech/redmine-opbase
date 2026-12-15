"""プラグインの予約の入力値の検証（backend側）

予約の追加API（plugin_reflect_routes.py）で検証し、400 invalid_inputを返すために使う
（1G-DESIGN-plugin-management.md 6.1節・6.2節）。規則はagentの`opbase_agent/plugin_input.py`と
同じ内容で置き、両方のテストで同じ入力例の表（`tests/fixtures/plugin_input_cases.json`）を使う。

各`validate_*`は、規則に合えば`None`、合わなければ利用者向けの理由（文字列）を返す。

対応要件: OPB-REQ-F0810
"""
from __future__ import annotations

import re

URL_MAX_LENGTH = 512
URL_PATTERN = r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/[A-Za-z0-9._~/-]+"
NAME_PATTERN = r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}"
REF_PATTERN = r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,99}"

_URL_RE = re.compile(URL_PATTERN)
_NAME_RE = re.compile(NAME_PATTERN)
_REF_RE = re.compile(REF_PATTERN)

_KINDS = ("add", "update", "delete")


class PluginInputError(ValueError):
    """予約の入力値が規則に合わない場合に送出する例外。`errors`は項目名→理由"""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(", ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def validate_url(value: str) -> str | None:
    if not isinstance(value, str) or not value:
        return "git URLを入力してください"
    if len(value) > URL_MAX_LENGTH:
        return f"git URLは{URL_MAX_LENGTH}文字以内で入力してください"
    # fullmatchを使う（`$`は末尾の改行の直前にも一致するため使わない）
    if _URL_RE.fullmatch(value) is None:
        return "git URLは https:// で始まる、記号を含まないURLを入力してください"
    return None


def validate_name(value: str) -> str | None:
    if not isinstance(value, str) or not value:
        return "名前を入力してください"
    if _NAME_RE.fullmatch(value) is None:
        return "名前は英数字・_・-（先頭は英数字か_）の64文字以内で入力してください"
    return None


def validate_ref(value: str) -> str | None:
    if not isinstance(value, str) or not value:
        return "refを入力してください"
    if _REF_RE.fullmatch(value) is None or ".." in value:
        return "refは英数字・.・_・/・-（先頭は英数字か_、..を含まない）の100文字以内で入力してください"
    return None


def derive_name(url: str) -> str | None:
    """URLの最後のパス要素から`.git`を除いたもの。決められなければNone"""
    if not isinstance(url, str):
        return None
    last = url.rstrip("/").rsplit("/", 1)[-1]
    if last.endswith(".git"):
        last = last[: -len(".git")]
    if validate_name(last) is not None:
        return None
    return last


def validate_reservation(reservation: dict) -> None:
    """1件の予約（`{kind, name, url, ref}`）を検証する。合わなければPluginInputError"""
    if not isinstance(reservation, dict):
        raise PluginInputError({"reservation": "予約の形式が正しくありません"})
    errors: dict[str, str] = {}
    kind = reservation.get("kind")
    if kind not in _KINDS:
        errors["kind"] = "予約の種別が正しくありません"
    name_error = validate_name(reservation.get("name"))  # type: ignore[arg-type]
    if name_error:
        errors["name"] = name_error
    url = reservation.get("url")
    ref = reservation.get("ref")
    if kind in ("add", "update"):
        url_error = validate_url(url)  # type: ignore[arg-type]
        if url_error:
            errors["url"] = url_error
        if ref is not None:
            ref_error = validate_ref(ref)
            if ref_error:
                errors["ref"] = ref_error
    elif kind == "delete":
        if url is not None:
            errors["url"] = "削除の予約にURLは指定できません"
        if ref is not None:
            errors["ref"] = "削除の予約にrefは指定できません"
    if errors:
        raise PluginInputError(errors)
