#!/usr/bin/env bats
# test/bats/python_selector.bats
# 単体テスト: select_python, python_is_311_or_later（lib/python_selector.sh）
# 根拠要件: OPB-REQ-F0619, OPB-REQ-F0620, OPB-REQ-F0621

source test/helpers/fake_python.sh

setup() {
  source lib/python_selector.sh
  BINDIR=$(fake_python_bindir)
  ORIG_PATH="$PATH"
  unset PYTHON
}

teardown() {
  rm -rf "$BINDIR"
  PATH="$ORIG_PATH"
  unset PYTHON
}

# ---- python_is_311_or_later ----

# OPB-REQ-F0621: 作り直し要否判定の基礎となる、単体でのバージョン判定
@test "[OPB-REQ-F0621] python_is_311_or_later: 3.11以上を成功と判定する" {
  fake_python_make 3.11 "$BINDIR/py311"
  run python_is_311_or_later "$BINDIR/py311"
  [ "$status" -eq 0 ]
}

@test "[OPB-REQ-F0621] python_is_311_or_later: 3.13を成功と判定する" {
  fake_python_make 3.13 "$BINDIR/py313"
  run python_is_311_or_later "$BINDIR/py313"
  [ "$status" -eq 0 ]
}

@test "[OPB-REQ-F0621] python_is_311_or_later: 3.11未満を失敗と判定する" {
  fake_python_make 3.9 "$BINDIR/py39"
  run python_is_311_or_later "$BINDIR/py39"
  [ "$status" -ne 0 ]
}

@test "[OPB-REQ-F0621] python_is_311_or_later: 実行できないパスは失敗と判定する（判定不能は作り直し対象）" {
  run python_is_311_or_later "$BINDIR/does-not-exist"
  [ "$status" -ne 0 ]
}

# ---- select_python: 環境変数PYTHON優先（OPB-REQ-F0619） ----

@test "[OPB-REQ-F0619] select_python: PYTHON指定が3.11以上ならそれを使う" {
  fake_python_make 3.12 "$BINDIR/custom-py"
  fake_python_make 3.9 "$BINDIR/python3"
  PATH="$BINDIR" PYTHON="$BINDIR/custom-py" select_python
  [ "$PYTHON_BIN" = "$BINDIR/custom-py" ]
}

# ---- select_python: PYTHON指定が使えない場合は失敗し、他候補へ切り替えない（OPB-REQ-F0620） ----

@test "[OPB-REQ-F0620] select_python: PYTHON指定が存在しない場合、python3が使えても失敗する" {
  fake_python_make 3.12 "$BINDIR/python3"
  PATH="$BINDIR" PYTHON="$BINDIR/does-not-exist" run select_python
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi "PYTHON"
}

@test "[OPB-REQ-F0620] select_python: PYTHON指定が3.11未満の場合、python3が使えても失敗する" {
  fake_python_make 3.9 "$BINDIR/custom-py"
  fake_python_make 3.12 "$BINDIR/python3"
  PATH="$BINDIR" PYTHON="$BINDIR/custom-py" run select_python
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi "3.11"
}

# ---- select_python: 自動候補探索の優先順位（OPB-REQ-F0619） ----

@test "[OPB-REQ-F0619] select_python: python3が3.11以上ならpython3を使う" {
  fake_python_make 3.12 "$BINDIR/python3"
  fake_python_make 3.11 "$BINDIR/python3.11"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3" ]
}

@test "[OPB-REQ-F0619] select_python: python3が3.11未満・python3.11が導入済みならpython3.11を使う" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.11 "$BINDIR/python3.11"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3.11" ]
}

@test "[OPB-REQ-F0619] select_python: python3.13とpython3.12が両方あればpython3.13を優先する" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.13 "$BINDIR/python3.13"
  fake_python_make 3.12 "$BINDIR/python3.12"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3.13" ]
}

# ---- select_python: 3.11以上が1つも見つからない場合（OPB-REQ-F0620） ----

@test "[OPB-REQ-F0620] select_python: 3.11以上のPythonが1つもない場合は失敗し導入例を表示する" {
  fake_python_make 3.9 "$BINDIR/python3"
  PATH="$BINDIR" run select_python
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi "dnf install"
}

@test "[OPB-REQ-F0620] select_python: 候補が1つも存在しない場合は失敗する" {
  PATH="$BINDIR" run select_python
  [ "$status" -ne 0 ]
}
