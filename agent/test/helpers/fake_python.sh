#!/usr/bin/env bash
# test/helpers/fake_python.sh
# python_selector.sh テスト用: 任意のバージョンを名乗るダミーPython実行ファイルを生成する

# fake_python_make()
# 指定バージョンを名乗るダミーPythonを作成する
# args: version（例: 3.9, 3.11, 3.13）, dest_path
fake_python_make() {
  local version="${1:?version required}"
  local dest="${2:?dest_path required}"
  cat > "$dest" <<EOF
#!/bin/sh
VERSION="$version"
if [ "\$1" = "--version" ]; then
    echo "Python \$VERSION"
    exit 0
fi
if [ "\$1" = "-c" ]; then
    MAJOR="\${VERSION%%.*}"
    MINOR="\${VERSION#*.}"
    if [ "\$MAJOR" -gt 3 ] || { [ "\$MAJOR" -eq 3 ] && [ "\$MINOR" -ge 11 ]; }; then
        exit 0
    else
        exit 1
    fi
fi
exit 1
EOF
  chmod +x "$dest"
}

# fake_python_bindir()
# ダミーPythonを配置するための一時ディレクトリを作成し、パスを返す
# stdout: directory path
fake_python_bindir() {
  mktemp -d
}
