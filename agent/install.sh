#!/bin/sh
# opbase-agent インストール・更新スクリプト
#
# 対象ホスト（RDCでRedmineワークスペースを作成したホスト）で、このリポジトリの agent/
# ディレクトリごと配置してから実行してください。
#
#   sudo ./install.sh [--with-auth] [--register <host:port> [--hostname-override <name>]]
#
# --with-auth を指定すると、opbaseへのログインに使う認証コンポーネント（opbase-auth、PAM認証）も
# 導入します（opbaseを動かすホストで指定します）。導入済みのホストでは、指定しなくても
# 認証コンポーネントも更新対象になります（OPB-REQ-F0629、1I-DESIGN-pam-authentication.md）。
#
# 初回導入・更新のいずれも同じコマンドで行います（既存の venv・agent.conf の有無で
# 自動的に判定します。OPB-REQ-F0613）。
#
# 初回導入の実行内容:
#   1. /opt/opbase-agent/venv に専用venvを構築し、opbase_agentパッケージをインストールする
#   2. /opt/opbase-agent/rdc-clone にグローバルRDCクローンを取得する
#   3. /etc/opbase-agent/agent.conf が無ければサンプルを配置する（既存の設定は上書きしない）
#   4. systemdユニット opbase-agent.service を登録し、有効化する
#
# 実行後、/etc/opbase-agent/agent.conf を編集してから
#   systemctl restart opbase-agent
# としてください（初回導入時は自動では起動しません）。
#
# 更新（導入済みホストで新しい版の agent/ を配置し本スクリプトを再実行した場合）の実行内容:
#   1. opbase-agent本体を配置された版へ更新する
#   2. グローバルRDCクローンが動作確認済みバージョン未満の場合のみ、そのバージョンへ更新する
#      （既に同じか新しい場合は変更しない。新しい場合は警告を表示する、OPB-REQ-F0610・F0618）
#   3. いずれかに変更があった場合のみ opbase-agent を自動的に再起動する（OPB-REQ-F0614）
#
# 新規インスタンス作成処理の実行中（OPB-REQ-F0615）、プラグインの反映の実行中（反映前の
# バックアップが残っている場合を含む、OPB-REQ-F0816・F0819）、またはRDCクローンに手作業の変更が
# ある場合（OPB-REQ-F0617）は、更新を行わず理由を表示して終了します。更新の途中で失敗した場合は、
# opbase-agent本体・RDCクローンとも更新前の状態のまま終了します（OPB-REQ-F0616）。

set -e

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
INSTALL_DIR=/opt/opbase-agent
CONFIG_DIR=/etc/opbase-agent
CONFIG_FILE="$CONFIG_DIR/agent.conf"
RDC_CLONE_DIR="$INSTALL_DIR/rdc-clone"
FINGERPRINT_FILE="$INSTALL_DIR/.agent-src-fingerprint"
# 認証コンポーネント（opbase-auth、OPB-REQ-F0629）
AUTH_UNIT_FILE=/etc/systemd/system/opbase-auth.service
AUTH_CONFIG_FILE="$CONFIG_DIR/auth.conf"
PAM_DIR=/etc/pam.d
PAM_SERVICE_FILE="$PAM_DIR/opbase"
DEFAULT_AUTH_ALLOWED_GROUP=opbase-admin
# opbase-agent本体・RDCクローンに変更があったか（update_flowが設定する。初回導入時はtrue）
CHANGED=true
# RDC本体（redmine-docker-workspace-tool）のclone元。公開HTTPSリポジトリから取得する
# （2026-08-30 design_log.md参照。`auto`サブコマンド実装済みのv0.9.6が公開リポジトリへ
# リリース済みのため、開発用非公開リポジトリからの取得は廃止した）。
RDC_CLONE_URL="https://github.com/futuremine-tech/redmine-docker-workspace-tool.git"
# このopbase-agent版が動作確認済みのRDCバージョン（下限）。RDC公開版の`--version`オプション
# （内部で`git describe --tags --abbrev=0`を実行）で確認できる（OPB-REQ-F0610、2026-09-25改訂:
# 「揃える」ではなく「このバージョン以上であることを保証する」方式。1A-DESIGN-agent-update-flow.md参照）。
RDC_PINNED_VERSION="v0.9.8d"

# opbase-agentの実行に使うPythonの選択関数（3.11以上、OPB-REQ-F0619〜F0621）。
. "$SCRIPT_DIR/lib/python_selector.sh"

# プラグインの反映の実行中かどうかの判定（1G-DESIGN-plugin-management.md 4.6節）。
. "$SCRIPT_DIR/lib/reflect_guard.sh"

# --register・--hostname-override・--with-authの引数解析（エージェント登録ネゴシエーション
# ツール、OPB-REQ-F0903・F0908、1H-DESIGN-agent-setup-negotiation.md 5.3・5.4節。
# 認証コンポーネント、OPB-REQ-F0629）。
. "$SCRIPT_DIR/lib/cli_args.sh"

# PAM設定の雛形の判定（認証コンポーネント、OPB-REQ-F0629）。
. "$SCRIPT_DIR/lib/auth_setup.sh"

# $1で指定したRDCクローンの`redmine-docker-workspace --version`出力からバージョン部分のみを返す
# （出力例: "redmine-docker-workspace v0.9.7"）。取得できない場合は空文字を返す。
rdc_version() {
    # --versionの出力は複数行（バージョン行の後にCopyright・Licenseの行が続く）のため、
    # 1行目のみを見る（`awk 'NR==1{...}'`で全行処理を防ぐ）。
    "$1/bin/redmine-docker-workspace" --version 2>/dev/null | awk 'NR==1{print $2; exit}'
}

# agent/src配下ファイルのsha256ハッシュ（opbase-agent本体の変更検知用、OPB-REQ-F0614）。
# pyproject.tomlのversionはリリースごとに上げる運用が無く参照できないため、決定論的な
# ハッシュ比較方式を採る（1A-DESIGN-agent-update-flow.md 2節参照）。
agent_src_fingerprint() {
    find "$SCRIPT_DIR/src" -type f -exec sha256sum {} \; | LC_ALL=C sort | sha256sum | cut -d' ' -f1
}

first_install() {
    if [ -d "$INSTALL_DIR/venv" ]; then
        if ! python_is_311_or_later "$INSTALL_DIR/venv/bin/python3"; then
            echo "==> 既存の実行環境が3.11未満のPythonで作られているため、作り直します: $INSTALL_DIR/venv"
            rm -rf "$INSTALL_DIR/venv"
        fi
    fi
    echo "==> venvを構築します: $INSTALL_DIR/venv"
    "$PYTHON_BIN" -m venv "$INSTALL_DIR/venv"
    "$INSTALL_DIR/venv/bin/pip" install --upgrade pip >/dev/null
    "$INSTALL_DIR/venv/bin/pip" install "$SCRIPT_DIR"

    if [ ! -d "$RDC_CLONE_DIR" ]; then
        echo "==> グローバルRDCクローンを取得します: $RDC_CLONE_DIR ($RDC_PINNED_VERSION)"
        git clone "$RDC_CLONE_URL" "$RDC_CLONE_DIR"
        git -C "$RDC_CLONE_DIR" checkout "$RDC_PINNED_VERSION"
    else
        echo "==> 既存のグローバルRDCクローンをそのまま使用します: $RDC_CLONE_DIR"
    fi

    if [ ! -f "$CONFIG_FILE" ]; then
        echo "==> 設定ファイルを配置します: $CONFIG_FILE（要編集）"
        mkdir -p "$CONFIG_DIR"
        cp "$SCRIPT_DIR/agent.conf.sample" "$CONFIG_FILE"
        chmod 600 "$CONFIG_FILE"
    else
        echo "==> 既存の設定ファイルをそのまま使用します: $CONFIG_FILE"
    fi

    echo "==> systemdユニットを登録します"
    cp "$SCRIPT_DIR/opbase-agent.service" /etc/systemd/system/opbase-agent.service
    systemctl daemon-reload
    systemctl enable opbase-agent

    agent_src_fingerprint > "$FINGERPRINT_FILE"

    echo
    echo "インストールが完了しました。$CONFIG_FILE を編集したうえで、以下を実行してください:"
    echo "  systemctl restart opbase-agent"
    echo "  systemctl status opbase-agent"
}

update_flow() {
    # OPB-REQ-F0615: 新規作成処理の実行中は、いずれも変更せず終了する。
    if pgrep -f "$RDC_CLONE_DIR/bin/redmine-docker-workspace auto" >/dev/null 2>&1; then
        echo "==> 新規インスタンス作成処理が実行中のため、更新しませんでした。"
        echo "    作成処理の完了後に、あらためて本スクリプトを実行してください。"
        exit 0
    fi

    # プラグインの反映の実行中（バックアップの保管領域にmetadata.jsonがある）は、いずれも変更
    # せず終了する。反映の途中でagentが止まった場合も、残ったバックアップを次の反映の開始時に
    # 確認できるよう、ここでは何も変更しない（1G-DESIGN-plugin-management.md 4.6節）。
    REFLECT_BACKUP_DIR=$(reflect_backup_dir "$CONFIG_FILE")
    if plugin_reflect_in_progress "$REFLECT_BACKUP_DIR"; then
        echo "==> プラグインの反映の実行中、または反映前のバックアップが残っているため、更新しませんでした。"
        echo "    反映の完了後（バックアップが残っている場合は、opbaseの画面で次の反映を開始する際に"
        echo "    削除してから）、あらためて本スクリプトを実行してください。"
        echo "    バックアップの保管領域: $REFLECT_BACKUP_DIR"
        exit 0
    fi

    echo "==> グローバルRDCクローンの最新情報を取得します"
    if ! git -C "$RDC_CLONE_DIR" fetch --tags origin; then
        echo "更新に失敗しました: グローバルRDCクローンの取得（git fetch）に失敗しました" >&2
        echo "opbase-agent本体・RDCクローンとも変更していません。" >&2
        exit 1
    fi

    # OPB-REQ-F0617: RDCクローンへの手作業の変更を保護する（未コミットの変更、または公開
    # リポジトリに存在しないコミット）。
    if [ -n "$(git -C "$RDC_CLONE_DIR" status --porcelain --untracked-files=no)" ]; then
        echo "==> グローバルRDCクローンに未コミットの変更があるため、更新しませんでした。"
        echo "    手作業の変更を確認・対処してから、あらためて本スクリプトを実行してください。"
        exit 0
    fi
    if ! git -C "$RDC_CLONE_DIR" merge-base --is-ancestor HEAD origin/main; then
        echo "==> グローバルRDCクローンが公開リポジトリに存在しないコミットを指しているため、"
        echo "    更新しませんでした。手作業の変更を確認・対処してから、あらためて本スクリプトを"
        echo "    実行してください。"
        exit 0
    fi

    # OPB-REQ-F0610（再改訂）・F0618: 「揃える」のではなく「以上であることを保証する」方式。
    # 古い場合のみ更新し、既に同じか新しい場合はRDCクローンを変更しない。
    OLD_RDC_COMMIT=$(git -C "$RDC_CLONE_DIR" rev-parse HEAD)
    PINNED_RDC_COMMIT=$(git -C "$RDC_CLONE_DIR" rev-parse "$RDC_PINNED_VERSION")
    RDC_ACTION=none
    if [ "$OLD_RDC_COMMIT" != "$PINNED_RDC_COMMIT" ]; then
        if git -C "$RDC_CLONE_DIR" merge-base --is-ancestor "$OLD_RDC_COMMIT" "$PINNED_RDC_COMMIT"; then
            RDC_ACTION=upgrade
        else
            RDC_ACTION=newer_than_pinned
        fi
    fi

    if [ "$RDC_ACTION" = upgrade ]; then
        echo "==> グローバルRDCクローンを $RDC_PINNED_VERSION へ更新します"
        if ! git -C "$RDC_CLONE_DIR" checkout "$RDC_PINNED_VERSION"; then
            git -C "$RDC_CLONE_DIR" checkout "$OLD_RDC_COMMIT"
            echo "更新に失敗しました: グローバルRDCクローンの更新（git checkout）に失敗しました" >&2
            echo "opbase-agent本体・RDCクローンとも更新前の状態のままです。" >&2
            exit 1
        fi
    fi

    # opbase-agent本体の更新（blue/green方式）。稼働中のvenvは、新しいvenvの構築が完全に
    # 成功するまで一切変更しない（OPB-REQ-F0616）。
    echo "==> opbase-agent本体をビルドします: $INSTALL_DIR/venv.new"
    rm -rf "$INSTALL_DIR/venv.new"
    if ! "$PYTHON_BIN" -m venv "$INSTALL_DIR/venv.new" \
        || ! "$INSTALL_DIR/venv.new/bin/pip" install --upgrade pip >/dev/null \
        || ! "$INSTALL_DIR/venv.new/bin/pip" install "$SCRIPT_DIR"; then
        rm -rf "$INSTALL_DIR/venv.new"
        if [ "$RDC_ACTION" = upgrade ]; then
            git -C "$RDC_CLONE_DIR" checkout "$OLD_RDC_COMMIT"
        fi
        echo "更新に失敗しました: opbase-agent本体のビルド（venv構築・pip install）に失敗しました" >&2
        echo "opbase-agent本体・RDCクローンとも更新前の状態のままです。" >&2
        exit 1
    fi
    rm -rf "$INSTALL_DIR/venv.old"
    mv "$INSTALL_DIR/venv" "$INSTALL_DIR/venv.old"
    mv "$INSTALL_DIR/venv.new" "$INSTALL_DIR/venv"
    rm -rf "$INSTALL_DIR/venv.old"

    # OPB-REQ-F0614: RDCクローン・opbase-agent本体のいずれにも変更が無かった場合は再起動しない。
    NEW_SRC_HASH=$(agent_src_fingerprint)
    OLD_SRC_HASH=""
    if [ -f "$FINGERPRINT_FILE" ]; then
        OLD_SRC_HASH=$(cat "$FINGERPRINT_FILE")
    fi
    CHANGED=false
    if [ "$RDC_ACTION" = upgrade ]; then
        CHANGED=true
    fi
    if [ "$NEW_SRC_HASH" != "$OLD_SRC_HASH" ]; then
        CHANGED=true
    fi
    echo "$NEW_SRC_HASH" > "$FINGERPRINT_FILE"

    CURRENT_RDC_VERSION=$(rdc_version "$RDC_CLONE_DIR")
    echo
    echo "現在のRDCバージョン: ${CURRENT_RDC_VERSION:-不明}"

    # OPB-REQ-F0618: RDCクローンが動作確認済みバージョンより新しい場合の警告。
    if [ "$RDC_ACTION" = newer_than_pinned ]; then
        echo "==> 警告: 現在のRDCバージョン（${CURRENT_RDC_VERSION:-不明}）は、この opbase-agent が"
        echo "    動作確認済みのバージョン（$RDC_PINNED_VERSION）と異なります（新しい版です）。"
        echo "    対応する新しい版の opbase-agent をこのホストへ配置し、本スクリプトを再実行する"
        echo "    ことをお勧めします。"
    fi

    if [ "$CHANGED" = true ]; then
        echo "==> opbase-agentを再起動します"
        systemctl restart opbase-agent
        echo "更新が完了し、opbase-agentを再起動しました。"
    else
        echo "変更はありませんでした（再起動しません）。"
    fi
}

# auth.confのOPBASE_AUTH_ALLOWED_GROUP（無い・空なら既定値）を返す。
auth_allowed_group() {
    group=""
    if [ -f "$AUTH_CONFIG_FILE" ]; then
        group=$(sed -n 's/^[[:space:]]*OPBASE_AUTH_ALLOWED_GROUP[[:space:]]*=[[:space:]]*//p' \
            "$AUTH_CONFIG_FILE" | tail -n 1 | sed 's/[[:space:]]*$//')
    fi
    echo "${group:-$DEFAULT_AUTH_ALLOWED_GROUP}"
}

# 認証コンポーネント（opbase-auth）の導入・更新（OPB-REQ-F0629、
# 1I-DESIGN-pam-authentication.md 5.5節）。既存の/etc/pam.d/opbase・auth.confは上書きしない。
install_or_update_auth() {
    if [ -f "$AUTH_UNIT_FILE" ]; then
        AUTH_NEW_INSTALL=false
    else
        AUTH_NEW_INSTALL=true
    fi

    # PAM設定の雛形を決められない場合は、何も変更せずに終了する
    if [ ! -e "$PAM_SERVICE_FILE" ]; then
        if ! PAM_CONTENT=$(pam_config_content "$PAM_DIR"); then
            echo "認証コンポーネントを導入できませんでした: $PAM_DIR に system-auth・common-auth のいずれも" >&2
            echo "見つからず、PAM設定（$PAM_SERVICE_FILE）の内容を決められません。" >&2
            echo "このホストのPAM構成に合わせて $PAM_SERVICE_FILE を作成してから、あらためて本スクリプトを" >&2
            echo "実行してください（opbase-agent本体のインストール/更新自体は完了しています）。" >&2
            exit 1
        fi
    fi

    if [ ! -f "$AUTH_CONFIG_FILE" ]; then
        echo "==> 認証コンポーネントの設定ファイルを配置します: $AUTH_CONFIG_FILE"
        mkdir -p "$CONFIG_DIR"
        cp "$SCRIPT_DIR/auth.conf.sample" "$AUTH_CONFIG_FILE"
        chmod 644 "$AUTH_CONFIG_FILE"
    fi

    ALLOWED_GROUP=$(auth_allowed_group)
    case "$ALLOWED_GROUP" in
        -* | *[!A-Za-z0-9_.-]*)
            echo "認証コンポーネントを導入できませんでした: $AUTH_CONFIG_FILE の OPBASE_AUTH_ALLOWED_GROUP" >&2
            echo "（$ALLOWED_GROUP）はグループ名として使えません。" >&2
            exit 1
            ;;
    esac
    if ! getent group "$ALLOWED_GROUP" >/dev/null 2>&1; then
        echo "==> ログインを許可するグループを作成します: $ALLOWED_GROUP"
        groupadd "$ALLOWED_GROUP"
    fi

    if [ ! -e "$PAM_SERVICE_FILE" ]; then
        echo "==> PAM設定を作成します: $PAM_SERVICE_FILE"
        printf '%s\n' "$PAM_CONTENT" > "$PAM_SERVICE_FILE"
        chmod 644 "$PAM_SERVICE_FILE"
    fi

    cp "$SCRIPT_DIR/opbase-auth.service" "$AUTH_UNIT_FILE"
    systemctl daemon-reload
    if [ "$AUTH_NEW_INSTALL" = true ]; then
        echo "==> 認証コンポーネント（opbase-auth）を起動します"
        systemctl enable --now opbase-auth
        echo
        echo "opbaseへのログインを許可するアカウントを、グループ $ALLOWED_GROUP に追加してください:"
        echo "  usermod -aG $ALLOWED_GROUP <ユーザー名>"
    elif [ "$CHANGED" = true ]; then
        echo "==> 認証コンポーネント（opbase-auth）を再起動します"
        systemctl restart opbase-auth
    fi
}

if ! parse_install_args "$@"; then
    exit 1
fi

PYTHON_BIN=""
if ! select_python; then
    exit 1
fi
echo "==> 使用するPython: $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"

if [ -d "$INSTALL_DIR/venv" ] && [ -f "$CONFIG_FILE" ]; then
    update_flow
else
    first_install
fi

if [ "$WITH_AUTH" = true ] || [ -f "$AUTH_UNIT_FILE" ]; then
    install_or_update_auth
fi

# エージェント登録ネゴシエーション（OPB-REQ-F0903・F0908）: --register指定時のみ、
# 通常のインストール/更新処理の完了後に実行する。
if [ -n "$REGISTER_TARGET" ]; then
    echo "==> opbase側へ登録します: $REGISTER_TARGET"
    if ! "$PYTHON_BIN" "$SCRIPT_DIR/register_client.py" --target "$REGISTER_TARGET" \
        --config "$CONFIG_FILE" ${HOSTNAME_OVERRIDE:+--hostname-override "$HOSTNAME_OVERRIDE"}; then
        echo "登録に失敗しました。インストール/更新自体は完了しています。" >&2
        echo "設定を確認のうえ、必要に応じて再実行してください。" >&2
        exit 1
    fi
    echo "==> 登録が完了したため、opbase-agentを再起動します"
    systemctl restart opbase-agent
fi
