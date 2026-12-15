#!/usr/bin/env bats
# test/bats/reflect_guard.bats
# 単体テスト: reflect_backup_dir, plugin_reflect_in_progress（lib/reflect_guard.sh）
# 根拠要件: OPB-REQ-F0816, OPB-REQ-F0819（1G-DESIGN-plugin-management.md 4.6節）

setup() {
  source lib/reflect_guard.sh
  WORK=$(mktemp -d)
}

teardown() {
  rm -rf "$WORK"
}

# ---- plugin_reflect_in_progress ----

@test "[OPB-REQ-F0816] plugin_reflect_in_progress: metadata.jsonがあれば実行中と判定する" {
  mkdir "$WORK/backup"
  echo '{"state": "in_progress"}' > "$WORK/backup/metadata.json"
  run plugin_reflect_in_progress "$WORK/backup"
  [ "$status" -eq 0 ]
}

@test "[OPB-REQ-F0816] plugin_reflect_in_progress: 保管領域が無ければ実行中でない" {
  run plugin_reflect_in_progress "$WORK/missing"
  [ "$status" -eq 1 ]
}

@test "[OPB-REQ-F0816] plugin_reflect_in_progress: 保管領域が空なら実行中でない" {
  mkdir "$WORK/backup"
  run plugin_reflect_in_progress "$WORK/backup"
  [ "$status" -eq 1 ]
}

@test "[OPB-REQ-F0819] plugin_reflect_in_progress: metadata.jsonが無ければ他のファイルがあっても実行中でない" {
  mkdir "$WORK/backup"
  : > "$WORK/backup/db_data.tar"
  run plugin_reflect_in_progress "$WORK/backup"
  [ "$status" -eq 1 ]
}

# ---- reflect_backup_dir ----

@test "[OPB-REQ-F0816] reflect_backup_dir: agent.confの値を返す" {
  printf 'OPBASE_URL=wss://x\nOPBASE_AGENT_BACKUP_DIR=/srv/opbase-backup\n' > "$WORK/agent.conf"
  run reflect_backup_dir "$WORK/agent.conf"
  [ "$status" -eq 0 ]
  [ "$output" = "/srv/opbase-backup" ]
}

@test "[OPB-REQ-F0816] reflect_backup_dir: 未設定なら既定値を返す" {
  printf 'OPBASE_URL=wss://x\n' > "$WORK/agent.conf"
  run reflect_backup_dir "$WORK/agent.conf"
  [ "$status" -eq 0 ]
  [ "$output" = "/var/lib/opbase-agent/backup" ]
}

@test "[OPB-REQ-F0816] reflect_backup_dir: コメント行の設定は使わない" {
  printf '# OPBASE_AGENT_BACKUP_DIR=/srv/commented\n' > "$WORK/agent.conf"
  run reflect_backup_dir "$WORK/agent.conf"
  [ "$status" -eq 0 ]
  [ "$output" = "/var/lib/opbase-agent/backup" ]
}

@test "[OPB-REQ-F0816] reflect_backup_dir: agent.confが無ければ既定値を返す" {
  run reflect_backup_dir "$WORK/missing.conf"
  [ "$status" -eq 0 ]
  [ "$output" = "/var/lib/opbase-agent/backup" ]
}
