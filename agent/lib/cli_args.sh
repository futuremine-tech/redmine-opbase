#!/bin/sh
# lib/cli_args.sh: install.shのCLI引数解析（エージェント登録ネゴシエーションツール、
# 1H-DESIGN-agent-setup-negotiation.md 5.3節参照）
#
# 対応要件: OPB-REQ-F0903, OPB-REQ-F0908, OPB-REQ-F0629（--with-auth、1I-DESIGN-pam-authentication.md 5.4節）
#
# install.shからのみsourceされる想定（単体では実行しない）。
# install.shは#!/bin/shで実行されるため、POSIX shの機能のみを使う。

# parse_install_args "$@": REGISTER_TARGET・HOSTNAME_OVERRIDE・WITH_AUTHを設定する。
#   --register <host:port>        登録ツールの接続先（例: 192.0.2.10:38380）
#   --hostname-override <name>    自己申告hostnameの上書き（--registerと併用時のみ有効）
#   --with-auth                   認証コンポーネント（opbase-auth）も導入する（値は取らない）
# 不正な引数（未知のオプション、値の欠落、--registerなしの--hostname-override単独指定）は
# 理由をstderrへ出して非ゼロを返す。
parse_install_args() {
    REGISTER_TARGET=""
    HOSTNAME_OVERRIDE=""
    WITH_AUTH=false

    while [ "$#" -gt 0 ]; do
        case "$1" in
            --register)
                if [ "$#" -lt 2 ]; then
                    echo "エラー: --registerには値（<host>:<port>）が必要です。" >&2
                    return 1
                fi
                REGISTER_TARGET="$2"
                shift 2
                ;;
            --hostname-override)
                if [ "$#" -lt 2 ]; then
                    echo "エラー: --hostname-overrideには値が必要です。" >&2
                    return 1
                fi
                HOSTNAME_OVERRIDE="$2"
                shift 2
                ;;
            --with-auth)
                WITH_AUTH=true
                shift
                ;;
            *)
                echo "エラー: 不明な引数「$1」（unknown-option）です。" >&2
                return 1
                ;;
        esac
    done

    if [ -n "$HOSTNAME_OVERRIDE" ] && [ -z "$REGISTER_TARGET" ]; then
        echo "エラー: --hostname-overrideは--registerと併用してください。" >&2
        return 1
    fi

    return 0
}
