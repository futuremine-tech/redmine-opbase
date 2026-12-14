# lib/reflect_guard.sh
# プラグインの反映の実行中かどうかの判定（install.shの更新処理のガード）
# 根拠要件: OPB-REQ-F0816, OPB-REQ-F0819（1G-DESIGN-plugin-management.md 4.6節）
#
# install.shからのみsourceされる想定（単体では実行しない）。
# install.shは#!/bin/shで実行されるため、POSIX shの機能のみを使う。

# agent.confのOPBASE_AGENT_BACKUP_DIR（未設定・ファイルが無い場合は既定値）を標準出力へ出す
# $1: agent.confのパス
# （config.pyのload()と同じく、行頭・行末の空白を除き、#で始まる行は無視し、後の行を優先する）
reflect_backup_dir() {
    _rg_dir=""
    if [ -f "$1" ]; then
        while IFS= read -r _rg_line || [ -n "$_rg_line" ]; do
            # 前後の空白を除く
            _rg_line=$(printf '%s' "$_rg_line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
            case "$_rg_line" in
                '#'*|'') continue ;;
                *=*) ;;
                *) continue ;;
            esac
            _rg_key=$(printf '%s' "${_rg_line%%=*}" | sed -e 's/[[:space:]]*$//')
            if [ "$_rg_key" = "OPBASE_AGENT_BACKUP_DIR" ]; then
                _rg_dir=$(printf '%s' "${_rg_line#*=}" | sed -e 's/^[[:space:]]*//')
            fi
        done < "$1"
    fi
    printf '%s\n' "${_rg_dir:-/var/lib/opbase-agent/backup}"
}

# バックアップの保管領域にmetadata.jsonがあれば（反映の実行中、または残存バックアップ）成功を返す
# $1: 保管領域のパス
plugin_reflect_in_progress() {
    [ -e "$1/metadata.json" ]
}
