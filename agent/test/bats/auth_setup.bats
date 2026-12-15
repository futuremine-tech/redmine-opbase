#!/usr/bin/env bats
# test/bats/auth_setup.bats
# 単体テスト: pam_config_content（lib/auth_setup.sh）
# 根拠要件: OPB-REQ-F0629（1I-DESIGN-pam-authentication.md 3節「PAMサービス設定」・5.4節）

setup() {
  source lib/auth_setup.sh
  PAMD=$(mktemp -d)
}

teardown() {
  rm -rf "$PAMD"
}

@test "[OPB-REQ-F0629] pam_config_content: system-authがあればRHEL系の内容を出力する" {
  touch "$PAMD/system-auth"
  run pam_config_content "$PAMD"
  [ "$status" -eq 0 ]
  echo "$output" | grep -Eq '^auth[[:space:]]+include[[:space:]]+system-auth$'
  echo "$output" | grep -Eq '^account[[:space:]]+include[[:space:]]+system-auth$'
  ! echo "$output" | grep -q "common-"
}

@test "[OPB-REQ-F0629] pam_config_content: common-authがあればDebian系の内容を出力する" {
  touch "$PAMD/common-auth"
  run pam_config_content "$PAMD"
  [ "$status" -eq 0 ]
  echo "$output" | grep -qx '@include common-auth'
  echo "$output" | grep -qx '@include common-account'
  ! echo "$output" | grep -q "system-auth"
}

@test "[OPB-REQ-F0629] pam_config_content: 両方ある場合はRHEL系を優先する" {
  touch "$PAMD/system-auth" "$PAMD/common-auth"
  run pam_config_content "$PAMD"
  [ "$status" -eq 0 ]
  echo "$output" | grep -q "include[[:space:]]*system-auth"
  ! echo "$output" | grep -q "@include"
}

@test "[OPB-REQ-F0629] pam_config_content: いずれも無ければ何も出力せず非ゼロを返す" {
  run pam_config_content "$PAMD"
  [ "$status" -ne 0 ]
  [ -z "$output" ]
}

@test "[OPB-REQ-F0629] pam_config_content: 存在しないディレクトリでは非ゼロを返す" {
  run pam_config_content "$PAMD/no-such-dir"
  [ "$status" -ne 0 ]
  [ -z "$output" ]
}
