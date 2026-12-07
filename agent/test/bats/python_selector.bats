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

# ---- list_versioned_pythons: PATH上のpython3.N系コマンドの列挙（OPB-REQ-F0619） ----

@test "[OPB-REQ-F0619] list_versioned_pythons: PATHの複数ディレクトリにあるpython3.Nを列挙する" {
  mkdir -p "$BINDIR/d1" "$BINDIR/d2"
  fake_python_make 3.15 "$BINDIR/d1/python3.15"
  fake_python_make 3.13 "$BINDIR/d2/python3.13"
  PATH="$BINDIR/d1:$BINDIR/d2" run list_versioned_pythons
  [ "$status" -eq 0 ]
  [ "$(printf '%s\n' "$output" | sort)" = "$(printf 'python3.13\npython3.15')" ]
}

@test "[OPB-REQ-F0619] list_versioned_pythons: python3.＋数字のみでない名前・実行権の無いファイル・ディレクトリを列挙しない" {
  fake_python_make 3.12 "$BINDIR/python3.12-config"
  fake_python_make 3.12 "$BINDIR/python3.12m"
  fake_python_make 3.12 "$BINDIR/python3-config"
  fake_python_make 3.12 "$BINDIR/python3."
  fake_python_make 3.14 "$BINDIR/python3.14"
  chmod -x "$BINDIR/python3.14"
  mkdir "$BINDIR/python3.16"
  fake_python_make 3.13 "$BINDIR/python3.13"
  PATH="$BINDIR" run list_versioned_pythons
  [ "$status" -eq 0 ]
  [ "$output" = "python3.13" ]
}

@test "[OPB-REQ-F0619] list_versioned_pythons: 空白を含むディレクトリ・存在しないディレクトリを含むPATHでも列挙する" {
  mkdir -p "$BINDIR/with space"
  fake_python_make 3.14 "$BINDIR/with space/python3.14"
  PATH="$BINDIR/no-such-dir:$BINDIR/with space" run list_versioned_pythons
  [ "$status" -eq 0 ]
  [ "$output" = "python3.14" ]
}

@test "[OPB-REQ-F0619] list_versioned_pythons: 候補が無い場合は何も出力せず成功する" {
  PATH="$BINDIR" run list_versioned_pythons
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

# ---- select_python: 固定リストに無い新しいバージョンの検出（OPB-REQ-F0619） ----

@test "[OPB-REQ-F0619] select_python: python3が3.11未満・python3.15のみ導入済みならpython3.15を使う" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.15 "$BINDIR/python3.15"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3.15" ]
}

@test "[OPB-REQ-F0619] select_python: python3.Nはバージョンを数値として比較する（python3.100をpython3.99より優先する）" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.99 "$BINDIR/python3.99"
  fake_python_make 3.100 "$BINDIR/python3.100"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3.100" ]
}

@test "[OPB-REQ-F0619] select_python: python3.15が3.11未満を名乗る場合は次に大きいpython3.14を使う" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.9 "$BINDIR/python3.15"
  fake_python_make 3.14 "$BINDIR/python3.14"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3.14" ]
}

@test "[OPB-REQ-F0619] select_python: python3が3.11以上ならpython3.15があってもpython3を使う" {
  fake_python_make 3.12 "$BINDIR/python3"
  fake_python_make 3.15 "$BINDIR/python3.15"
  PATH="$BINDIR" select_python
  [ "$PYTHON_BIN" = "python3" ]
}

@test "[OPB-REQ-F0619] select_python: PATHの複数ディレクトリに同名のpython3.Nがあっても選択できる" {
  mkdir -p "$BINDIR/d1" "$BINDIR/d2"
  fake_python_make 3.9 "$BINDIR/d1/python3"
  fake_python_make 3.14 "$BINDIR/d1/python3.14"
  fake_python_make 3.14 "$BINDIR/d2/python3.14"
  PATH="$BINDIR/d1:$BINDIR/d2" select_python
  [ "$PYTHON_BIN" = "python3.14" ]
}

@test "[OPB-REQ-F0619] select_python: 空白を含むPATHのディレクトリにあるpython3.Nを選択できる" {
  mkdir -p "$BINDIR/with space"
  fake_python_make 3.14 "$BINDIR/with space/python3.14"
  PATH="$BINDIR/with space" select_python
  [ "$PYTHON_BIN" = "python3.14" ]
}

@test "[OPB-REQ-F0619] select_python: python3.12-config等、python3.＋数字のみでない名前は選択しない" {
  fake_python_make 3.9 "$BINDIR/python3"
  fake_python_make 3.12 "$BINDIR/python3.12-config"
  fake_python_make 3.12 "$BINDIR/python3.12m"
  PATH="$BINDIR" run select_python
  [ "$status" -ne 0 ]
}

# ---- select_python: 未検出時のsudo経由での指定方法の案内（OPB-REQ-F0620） ----

@test "[OPB-REQ-F0620] select_python: 3.11以上のPythonが無い場合、sudo経由でのPYTHONの指定方法を表示する" {
  fake_python_make 3.9 "$BINDIR/python3"
  PATH="$BINDIR" run select_python
  [ "$status" -ne 0 ]
  echo "$output" | grep -q "sudo PYTHON=/usr/bin/python3.11 ./install.sh"
}
