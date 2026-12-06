#!/usr/bin/env bash
# delete-workspace.sh: メンテナンス用スクリプト。opbase-targets.d/へ登録済みの
# ワークスペースを削除する。
#
# 実行内容:
#   1. docker compose down（対象workspace_path、失敗しても続行）
#   2. ワークスペースディレクトリ自体を削除（rm -rf相当。失敗した場合はここで中止、
#      opbase-targets.d/の削除・app再起動は行わない）
#   3. opbase-targets.d/<workspace-name>.yml の削除
#   4. opbase自体の再起動（opbase-targets.d/の再読み込みを反映させるため。ライブリロードの
#      仕組みが無いため、appコンテナの再起動で対応する）
#
# 使い方:
#   scripts/delete-workspace.sh [--dry-run] <workspace-name>
#
#   <workspace-name> は opbase-targets.d/<workspace-name>.yml のファイル名（拡張子除く）。
#   --dry-run を指定すると、確認プロンプトを出さず、実行内容を表示するのみで何も実行しない。
#
# 2026-09-04改訂: step 2をRDCのclean相当からワークスペースディレクトリ自体の削除へ変更した。
# RDCのcleanは`files/`・`plugins/`・`themes/`等の一部ディレクトリを削除せず残す仕様であり、
# 「削除」という名前のスクリプトにもかかわらず実際にはこれらが残置される不具合が実機確認で
# 判明したため（opbase本体の「破棄して終了」機能で修正したのと同じ原因、
# 18-DESIGN-provisioning-failure-recovery.md・0C-REQUIREMENTS-CHANGE-discard-force-delete.md
# 参照）。
#
# 制約: ローカルホスト専用（2026-09-01、ユーザー確認済み）。docker compose down・ディレクトリ
# 削除はopbase-agentのWebSocket経由ではなく、本スクリプトを実行しているホスト上で直接
# workspace_pathへcdして実行する。workspace_pathが別ホスト（リモートのopbase-agent導入先）
# を指す登録の場合、対象ディレクトリがローカルに存在せず正しく動作しない
# （docker compose downは警告のみで継続するが、ディレクトリ削除は失敗して中止する）。

set -u

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

dry_run=false
workspace_name=""

for arg in "$@"; do
  case "$arg" in
    --dry-run)
      dry_run=true
      ;;
    -h|--help)
      echo "使い方: $0 [--dry-run] <workspace-name>"
      exit 0
      ;;
    *)
      if [ -n "$workspace_name" ]; then
        echo "ERROR: 引数が複数指定されています: $workspace_name, $arg" >&2
        exit 1
      fi
      workspace_name="$arg"
      ;;
  esac
done

if [ -z "$workspace_name" ]; then
  echo "使い方: $0 [--dry-run] <workspace-name>" >&2
  exit 1
fi

target_yml="$REPO_ROOT/opbase-targets.d/${workspace_name}.yml"

if [ ! -f "$target_yml" ]; then
  echo "ERROR: $target_yml が見つかりません" >&2
  exit 1
fi

# workspace_path/display_nameを抽出する。registry.create_entry()（ruamel_yaml）が
# 書き出す "key: \"value\"" 形式のシンプルなscalarを想定した簡易パーサ（フルなYAML
# パーサは要求しない、メンテナンス用スクリプトのため）。
extract_yaml_value() {
  local key="$1" file="$2"
  sed -nE "s/^${key}:[[:space:]]*\"?([^\"]*)\"?[[:space:]]*\$/\\1/p" "$file" | head -n1
}

workspace_path=$(extract_yaml_value "workspace_path" "$target_yml")
display_name=$(extract_yaml_value "display_name" "$target_yml")

if [ -z "$workspace_path" ]; then
  echo "ERROR: $target_yml から workspace_path を取得できませんでした" >&2
  exit 1
fi

if [ "$dry_run" = true ]; then
  echo "[dry-run] 以下を実行します（実際には何も変更しません）:"
  echo "  1. cd \"$workspace_path\" && docker compose down　（失敗しても続行）"
  echo "  2. rm -rf \"$workspace_path\"　（失敗したら中止）"
  echo "  3. rm \"$target_yml\""
  echo "  4. (cd \"$REPO_ROOT\" && docker compose restart app)"
  exit 0
fi

printf 'ワークスペース %s（%s）を本当に削除しますか？ (y/N): ' "$workspace_name" "$display_name"
read -r answer
case "$answer" in
  y|Y|yes|YES)
    ;;
  *)
    echo "中止しました。"
    exit 0
    ;;
esac

echo "==> docker compose down（$workspace_path）"
if [ -d "$workspace_path" ]; then
  (cd "$workspace_path" && docker compose down) || echo "WARNING: docker compose down に失敗しましたが続行します"
else
  echo "WARNING: $workspace_path が存在しないためdocker compose downをスキップします"
fi

echo "==> ワークスペースディレクトリを削除（$workspace_path）"
if ! rm -rf "$workspace_path"; then
  echo "ERROR: ワークスペースディレクトリの削除に失敗しました。中止します（opbase-targets.d/の削除・opbaseの再起動は行いません）" >&2
  exit 1
fi

echo "==> opbase-targets.d/${workspace_name}.yml を削除"
rm -f "$target_yml"

echo "==> opbaseを再起動して画面へ反映"
(cd "$REPO_ROOT" && docker compose restart app)

echo "完了しました。"
