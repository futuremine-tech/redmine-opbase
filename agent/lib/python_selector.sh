# lib/python_selector.sh
# opbase-agentのインストーラが使用するPython（3.11以上）を選択する
# 根拠要件: OPB-REQ-F0619, OPB-REQ-F0620, OPB-REQ-F0621
#
# install.shからのみsourceされる想定（単体では実行しない）。

# 引数のコマンドがPython 3.11以上かどうかを判定する
python_is_311_or_later() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null
}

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

    for CANDIDATE in python3 python3.13 python3.12 python3.11; do
        if command -v "$CANDIDATE" >/dev/null 2>&1 && python_is_311_or_later "$CANDIDATE"; then
            PYTHON_BIN="$CANDIDATE"
            return 0
        fi
    done

    echo "エラー: Python 3.11以上が見つかりませんでした。" >&2
    echo "  例: sudo dnf install -y python3.11" >&2
    echo "  導入後、環境変数PYTHONで使用するPythonを明示的に指定することもできます。" >&2
    return 1
}
