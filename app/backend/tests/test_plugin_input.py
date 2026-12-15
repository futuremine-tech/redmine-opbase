"""opbase.targets.plugin_input の単体テスト

予約の追加APIで使う入力規則（1G-DESIGN-plugin-management.md 6.1節・6.2節）。
入力例の表はagentと同じファイル内容（tests/fixtures/plugin_input_cases.json）を使う。

対応要件: OPB-REQ-F0810, OPB-REQ-F0811
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from opbase.targets.plugin_input import (
    URL_MAX_LENGTH,
    PluginInputError,
    derive_name,
    validate_name,
    validate_ref,
    validate_reservation,
    validate_url,
)

_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "plugin_input_cases.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("value", _CASES["url"]["valid"])
def test_validate_url_accepts_valid(value: str) -> None:
    """[OPB-REQ-F0810] 正常系: httpsのgit URLを受け付ける"""
    assert validate_url(value) is None


@pytest.mark.parametrize("value", _CASES["url"]["invalid"])
def test_validate_url_rejects_invalid(value: str) -> None:
    """[OPB-REQ-F0810] 異常系: https以外・シェル特殊文字・制御文字・`-`始まり等を拒否する"""
    assert isinstance(validate_url(value), str)


def test_validate_url_length_boundary() -> None:
    """[OPB-REQ-F0810] 境界値: 512文字まで受け付け、513文字は拒否する"""
    prefix = "https://example.com/"
    at_limit = prefix + "a" * (URL_MAX_LENGTH - len(prefix))
    assert len(at_limit) == URL_MAX_LENGTH
    assert validate_url(at_limit) is None
    assert isinstance(validate_url(at_limit + "a"), str)


@pytest.mark.parametrize("value", _CASES["name"]["valid"])
def test_validate_name_accepts_valid(value: str) -> None:
    """[OPB-REQ-F0810] 正常系"""
    assert validate_name(value) is None


@pytest.mark.parametrize("value", _CASES["name"]["invalid"])
def test_validate_name_rejects_invalid(value: str) -> None:
    """[OPB-REQ-F0810] 異常系: パス区切り・`..`・`-`始まり等を拒否する"""
    assert isinstance(validate_name(value), str)


def test_validate_name_length_boundary() -> None:
    """[OPB-REQ-F0810] 境界値: 64文字まで受け付け、65文字は拒否する"""
    assert validate_name("a" * 64) is None
    assert isinstance(validate_name("a" * 65), str)


@pytest.mark.parametrize("value", _CASES["ref"]["valid"])
def test_validate_ref_accepts_valid(value: str) -> None:
    """[OPB-REQ-F0810] 正常系"""
    assert validate_ref(value) is None


@pytest.mark.parametrize("value", _CASES["ref"]["invalid"])
def test_validate_ref_rejects_invalid(value: str) -> None:
    """[OPB-REQ-F0810] 異常系: `-`始まり（gitのオプション注入）・`..`等を拒否する"""
    assert isinstance(validate_ref(value), str)


def test_validate_ref_length_boundary() -> None:
    """[OPB-REQ-F0810] 境界値: 100文字まで受け付け、101文字は拒否する"""
    assert validate_ref("a" * 100) is None
    assert isinstance(validate_ref("a" * 101), str)


@pytest.mark.parametrize(("url", "expected"), _CASES["derive_name"])
def test_derive_name(url: str, expected: str | None) -> None:
    """[OPB-REQ-F0810] URLの最後のパス要素から`.git`を除いた名前を決める"""
    assert derive_name(url) == expected


def test_validate_reservation_accepts_add_update_delete() -> None:
    """[OPB-REQ-F0811] 正常系: 追加・更新・削除の各予約を受け付ける"""
    url = "https://github.com/example/redmine_agile.git"
    validate_reservation({"kind": "add", "name": "redmine_agile", "url": url, "ref": None})
    validate_reservation({"kind": "update", "name": "redmine_agile", "url": url, "ref": "v1.0.0"})
    validate_reservation({"kind": "delete", "name": "redmine_agile", "url": None, "ref": None})


def test_validate_reservation_rejects_invalid_field_with_field_name() -> None:
    """[OPB-REQ-F0811] 異常系: 不正な項目を項目名付きで報告する"""
    with pytest.raises(PluginInputError) as excinfo:
        validate_reservation(
            {"kind": "add", "name": "../etc", "url": "http://example.com/x", "ref": "-b"}
        )
    assert set(excinfo.value.errors) == {"name", "url", "ref"}


@pytest.mark.parametrize(
    "reservation",
    [
        {"kind": "install", "name": "a", "url": "https://example.com/a", "ref": None},
        {"kind": "add", "name": "a", "url": None, "ref": None},
        {"kind": "add", "name": 1, "url": "https://example.com/a", "ref": None},
    ],
)
def test_validate_reservation_rejects_malformed(reservation: dict) -> None:
    """[OPB-REQ-F0811] 異常系: 未知の種別・URLの欠落・文字列でない値を拒否する"""
    with pytest.raises(PluginInputError):
        validate_reservation(reservation)


def test_cases_table_is_identical_to_agent() -> None:
    """[OPB-REQ-F0810] backendとagentの入力例の表が同一内容である（規則の一致の前提）"""
    backend_table = Path(__file__).parent / "fixtures" / "plugin_input_cases.json"
    agent_table = (
        Path(__file__).resolve().parents[3] / "agent" / "tests" / "fixtures" / "plugin_input_cases.json"
    )
    assert agent_table.read_bytes() == backend_table.read_bytes()


def test_rule_constants_are_identical_to_agent() -> None:
    """[OPB-REQ-F0810] 規則の定義（正規表現・長さの上限）をagentと同じ内容で置く"""
    import ast

    def _constants(path: Path) -> dict:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        result = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id.isupper():
                    result[target.id] = ast.unparse(node.value)
        return result

    repo = Path(__file__).resolve().parents[3]
    backend = _constants(repo / "app" / "backend" / "src" / "opbase" / "targets" / "plugin_input.py")
    agent = _constants(repo / "agent" / "src" / "opbase_agent" / "plugin_input.py")
    assert {"URL_MAX_LENGTH", "URL_PATTERN", "NAME_PATTERN", "REF_PATTERN"} <= set(backend)
    assert backend == agent
