#!/bin/sh
# lib/auth_setup.sh: 認証コンポーネント（opbase-auth）の導入補助
# （1I-DESIGN-pam-authentication.md 3節「PAMサービス設定」・5.4節参照）
#
# 対応要件: OPB-REQ-F0629
#
# install.shからのみsourceされる想定（単体では実行しない）。POSIX shの機能のみを使う。

# pam_config_content <pam.dのディレクトリ>: /etc/pam.d/opbase に書く内容を標準出力へ出す。
#   <dir>/system-auth があればRHEL系、<dir>/common-auth があればDebian系の内容。
#   いずれも無ければ何も出力せず非ゼロを返す。
pam_config_content() {
    if [ -f "$1/system-auth" ]; then
        printf '%s\n' \
            "# opbase-auth（opbaseへのログイン）用のPAM設定（install.shが作成）" \
            "auth     include  system-auth" \
            "account  include  system-auth"
        return 0
    fi
    if [ -f "$1/common-auth" ]; then
        printf '%s\n' \
            "# opbase-auth（opbaseへのログイン）用のPAM設定（install.shが作成）" \
            "@include common-auth" \
            "@include common-account"
        return 0
    fi
    return 1
}
