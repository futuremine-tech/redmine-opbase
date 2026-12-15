#!/usr/bin/env bats
# test/bats/cli_args.bats
# 単体テスト: parse_install_args（lib/cli_args.sh）
# 根拠要件: OPB-REQ-F0903, OPB-REQ-F0908（1H-DESIGN-agent-setup-negotiation.md 5.3・6節）

setup() {
  source lib/cli_args.sh
  unset REGISTER_TARGET
  unset HOSTNAME_OVERRIDE
}

# ---- 正常系 ----

@test "[OPB-REQ-F0903] parse_install_args: --registerのみ指定するとREGISTER_TARGETに設定される" {
  parse_install_args --register 192.0.2.10:38380
  [ "$?" -eq 0 ]
  [ "$REGISTER_TARGET" = "192.0.2.10:38380" ]
  [ -z "$HOSTNAME_OVERRIDE" ]
}

@test "[OPB-REQ-F0908] parse_install_args: --registerと--hostname-overrideを併用できる" {
  parse_install_args --register 192.0.2.10:38380 --hostname-override redmine-host-03
  [ "$?" -eq 0 ]
  [ "$REGISTER_TARGET" = "192.0.2.10:38380" ]
  [ "$HOSTNAME_OVERRIDE" = "redmine-host-03" ]
}

@test "[OPB-REQ-F0903] parse_install_args: 引数が無ければ両方とも空のまま成功する（通常のインストール/更新のみ）" {
  parse_install_args
  [ "$?" -eq 0 ]
  [ -z "$REGISTER_TARGET" ]
  [ -z "$HOSTNAME_OVERRIDE" ]
}

# ---- 異常系 ----

@test "[OPB-REQ-F0908] parse_install_args: --hostname-overrideを--register無しで単独指定するとエラーになる" {
  run parse_install_args --hostname-override redmine-host-03
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi -- "--register"
}

@test "[OPB-REQ-F0903] parse_install_args: 未知の引数はエラーになる" {
  run parse_install_args --unknown-option foo
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi "unknown-option"
}

@test "[OPB-REQ-F0903] parse_install_args: --registerの値が欠落しているとエラーになる" {
  run parse_install_args --register
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi -- "--register"
}

@test "[OPB-REQ-F0908] parse_install_args: --hostname-overrideの値が欠落しているとエラーになる" {
  run parse_install_args --register 192.0.2.10:38380 --hostname-override
  [ "$status" -ne 0 ]
  echo "$output" | grep -qi -- "--hostname-override"
}

# ---- --with-auth（認証コンポーネントの導入、1I-DESIGN-pam-authentication.md 5.4節） ----

@test "[OPB-REQ-F0629] parse_install_args: --with-authを指定するとWITH_AUTH=trueになる" {
  parse_install_args --with-auth
  [ "$?" -eq 0 ]
  [ "$WITH_AUTH" = "true" ]
  [ -z "$REGISTER_TARGET" ]
}

@test "[OPB-REQ-F0629] parse_install_args: --with-auth未指定ならWITH_AUTH=falseになる" {
  WITH_AUTH=true
  parse_install_args
  [ "$?" -eq 0 ]
  [ "$WITH_AUTH" = "false" ]
}

@test "[OPB-REQ-F0629] parse_install_args: --with-authと--registerを併用できる（順序を問わない）" {
  parse_install_args --register 192.0.2.10:38380 --with-auth
  [ "$?" -eq 0 ]
  [ "$WITH_AUTH" = "true" ]
  [ "$REGISTER_TARGET" = "192.0.2.10:38380" ]

  parse_install_args --with-auth --register 192.0.2.10:38380 --hostname-override h1
  [ "$?" -eq 0 ]
  [ "$WITH_AUTH" = "true" ]
  [ "$HOSTNAME_OVERRIDE" = "h1" ]
}

@test "[OPB-REQ-F0629] parse_install_args: --with-authは値を取らない（後続の値は未知の引数として拒否する）" {
  run parse_install_args --with-auth yes
  [ "$status" -ne 0 ]
  echo "$output" | grep -q "yes"
}
