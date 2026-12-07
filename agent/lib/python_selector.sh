# lib/python_selector.sh
# opbase-agentのインストーラが使用するPython（3.11以上）を選択する
# 根拠要件: OPB-REQ-F0619, OPB-REQ-F0620, OPB-REQ-F0621
#
# install.shからのみsourceされる想定（単体では実行しない）。
# install.shは#!/bin/shで実行されるため、POSIX shの機能のみを使う。

# 引数のコマンドがPython 3.11以上かどうかを判定する
python_is_311_or_later() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null
}

# PATH上のpython3.N系コマンド名を標準出力へ1行ずつ出力する（OPB-REQ-F0619）
# 名前が「python3.」＋数字のみのものに限る（python3.12-config等は除外）。順不同・重複あり。
# 外部コマンドに依存せず、サブシェル内で列挙するため呼び出し側への副作用は無い。
list_versioned_pythons() (
    IFS=:
    for _dir in $PATH; do
        [ -n "$_dir" ] || _dir=.
        for _path in "$_dir"/python3.*; do
            [ -f "$_path" ] && [ -x "$_path" ] || continue
            _name=${_path##*/}
            case $_name in
                python3.|python3.*[!0-9]*) continue ;;
            esac
            printf '%s\n' "$_name"
        done
    done
)

# 使用するPythonを選択し、$PYTHON_BINへ格納する（OPB-REQ-F0619・F0620）
select_python() {
    if [ -n "${PYTHON:-}" ]; then
        if ! command -v "$PYTHON" >/dev/null 2>&1; then
            echo "エラー: 環境変数PYTHONで指定されたPython「$PYTHON」が見つかりません。" >&2
            return 1
        fi
        if ! python_is_311_or_later "$PYTHON"; then
            echo "エラー: 環境変数PYTHONで指定されたPython「$PYTHON」はバージョン3.11未満です。" >&2
            return 1
        fi
        PYTHON_BIN="$PYTHON"
        return 0
    fi

    if command -v python3 >/dev/null 2>&1 && python_is_311_or_later python3; then
        PYTHON_BIN=python3
        return 0
    fi

    # python3.Nのうち3.11以上と判定されたものから、Nが最大のものを選ぶ（数値比較）。
    # 候補名はlist_versioned_pythonsで「python3.」＋数字のみに限定済みのため、
    # 引用符なしの展開でも単語分割・パス名展開の影響を受けない。
    _best=""
    _best_minor=-1
    for _candidate in $(list_versioned_pythons); do
        _minor=${_candidate#python3.}
        [ "$_minor" -gt "$_best_minor" ] 2>/dev/null || continue
        if python_is_311_or_later "$_candidate"; then
            _best="$_candidate"
            _best_minor="$_minor"
        fi
    done
    if [ -n "$_best" ]; then
        PYTHON_BIN="$_best"
        return 0
    fi

    echo "エラー: Python 3.11以上が見つかりませんでした。" >&2
    echo "  例: sudo dnf install -y python3.11" >&2
    echo "  導入済みのPythonを使う場合は、環境変数PYTHONで明示的に指定してください。" >&2
    echo "  sudo経由で実行する場合、sudoは環境変数を引き継がないため、sudoの呼び出し自体に渡してください:" >&2
    echo "    sudo PYTHON=/usr/bin/python3.11 ./install.sh" >&2
    return 1
}
