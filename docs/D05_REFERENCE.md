# リファレンス

## 設定ファイル（opbase.cnf）

| 変数名 | 必須 | 説明 |
|---|---|---|
| `OPBASE_AGENT_SHARED_SECRET` | 必須 | opbase-agentとの通信認証に使う共有シークレット |
| `OPBASE_RELATIVE_URL_ROOT` | 任意 | 本アプリをサブパスで公開する場合のパス（例: `/opbase`）。未指定時はルート（`/`）で動作します |
| `OPBASE_APP_TITLE` | 任意 | アプリケーションタイトル文字列。ログイン画面・ログイン後のヘッダ領域に表示します。未設定・空文字の場合はどちらにも表示しません（本アプリ自体は既定値を持ちません）。`opbase.cnf.sample`には参考値として「Redmine運用基盤(opbase)」を設定済みです |
| `OPBASE_EVENT_RETENTION_DAYS` | 任意 | イベント監視パネルの保持期間（日数）。未指定時は90日 |
| `OPBASE_MONITORED_PROCESSES` | 任意 | プロセス異常検知の対象プロセス名（カンマ区切り）。未指定時は`dockerd,sshd` |
| `OPBASE_THRESHOLD_CPU_WARNING_PCT` | 任意 | CPU使用率のwarningしきい値（%）。未指定時は95 |
| `OPBASE_THRESHOLD_CPU_CRITICAL_STREAK` | 任意 | CPU使用率が上記を連続して超過した回数がこの値に達するとcritical。未指定時は3（既定30秒間隔なので約90秒間の持続） |
| `OPBASE_THRESHOLD_MEM_WARNING_PCT` / `OPBASE_THRESHOLD_MEM_CRITICAL_PCT` | 任意 | メモリ使用率のwarning/criticalしきい値（%）。未指定時は85/95 |
| `OPBASE_THRESHOLD_DISK_WARNING_PCT` / `OPBASE_THRESHOLD_DISK_CRITICAL_PCT` | 任意 | ディスク使用率のwarning/criticalしきい値（%）。未指定時は80/90 |
| `OPBASE_THRESHOLD_LOGIN_FAILURE_COUNT` / `OPBASE_THRESHOLD_LOGIN_FAILURE_WINDOW_SECONDS` | 任意 | ログイン失敗（opbase自身・Redmine本体いずれも共通）のしきい値回数・時間窓（秒）。未指定時は5回/300秒 |
| `OPBASE_THRESHOLD_TWOFA_FAILURE_COUNT` / `OPBASE_THRESHOLD_TWOFA_FAILURE_WINDOW_SECONDS` | 任意 | Redmine二要素認証の再試行（コード誤り。ロックアウトとなる3回目は対象外）のしきい値回数・時間窓（秒）。未指定時は3回/300秒 |
| `OPBASE_SMTP_HOST` | 任意 | critical重要度イベントのメール通知に使うSMTPサーバ。未設定時はメール通知機能自体が無効になります |
| `OPBASE_SMTP_PORT` | 任意 | SMTPポート。未指定時は587（STARTTLS） |
| `OPBASE_SMTP_USE_TLS` | 任意 | STARTTLSを使うかどうか。未指定時はtrue |
| `OPBASE_SMTP_USERNAME` / `OPBASE_SMTP_PASSWORD` | 任意 | SMTP認証が必要な場合のみ指定します |
| `OPBASE_SMTP_FROM` | `OPBASE_SMTP_HOST`設定時は必須 | メール送信元アドレス |
| `OPBASE_ALERT_EMAIL_TO` | `OPBASE_SMTP_HOST`設定時は必須 | 通知先メールアドレス（カンマ区切りで複数指定可） |

監視対象インスタンスの登録は `opbase.cnf` ではなく `opbase-targets.d/`
配下のレジストリファイルで行います（[D01_SETUP.md](D01_SETUP.md)「インストール手順」参照）。

ホストの公開アドレス・ポートを変更したい場合は、`docker-compose.yml` の `app` サービスの
`ports:` を直接編集してください。

## 設定ファイル（agent.conf）

`opbase-agent`の設定ファイルです。配置先は`/etc/opbase-agent/agent.conf`で、`install.sh`の初回
実行時にサンプルから作成されます（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「インストール手順」参照）。
変更後は`sudo systemctl restart opbase-agent`で反映します。

`OPBASE_URL`・`OPBASE_AGENT_SHARED_SECRET`・`OPBASE_AGENT_HOSTNAME_OVERRIDE`は、`install.sh`の
`--register`（`--hostname-override`）指定時に登録ツールが自動設定します
（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「インストール手順」参照）。

**必須設定**

| 設定項目 | 設定内容 | 備考 |
|---|---|---|
| `OPBASE_URL` | opbaseのWebSocketエンドポイント（例: `wss://ops.example.com/opbase/ws/agent`） | `--register`で自動設定できます。手動で設定する場合は、Web UIと同じリバースプロキシ経由のURLを指定してください（リバースプロキシ側に必要な設定は[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」参照） |
| `OPBASE_AGENT_SHARED_SECRET` | `opbase.cnf`と同じ値 | `--register`で自動設定できます |

**ホストの識別**

| 設定項目 | 設定内容 | 備考 |
|---|---|---|
| `OPBASE_AGENT_HOSTNAME_OVERRIDE` | このホストの識別子（hostname）を明示的に指定する場合の値 | 任意。未設定時は`hostname`コマンドの結果を使います。`opbase-targets.d/`の`host_id`と一致させてください（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「host_idの注意点」参照） |

**新規インスタンス作成機能をこのホストで使う場合**（使わないホストでは設定不要です）

| 設定項目 | 設定内容 | 備考 |
|---|---|---|
| `OPBASE_AGENT_PUBLIC_HOST` | このホストの外部公開用ホスト名/IP | いずれか一方でも未設定のホストは、新規作成画面の対象ホスト選択肢に表示されません |
| `OPBASE_AGENT_WORKSPACE_DIR` | 新規ワークスペースの作成先ベースディレクトリ | 同上 |
| `OPBASE_AGENT_PUBLIC_SCHEME` | 登録されるURLのスキーム（`http`または`https`） | 任意。未設定時は`http` |
| `OPBASE_AGENT_APACHE_PUBLISH_DIR` | 公開設定ファイルの書き込み先ディレクトリ（絶対パス） | Apache側の基本構成で読み込み対象としているディレクトリと一致させること。相対パスを指定すると`opbase-agent`の起動に失敗します |
| `OPBASE_AGENT_APACHE_CONFIGTEST_CMD`／`OPBASE_AGENT_APACHE_RELOAD_CMD` | 構文検証・reloadに使うコマンド | 任意。未設定時はRocky Linux等のRHEL系`httpd`向けの既定値を使います |
| `OPBASE_AGENT_APACHE_INCLUDES_CMD` | 設定ファイルの一覧の取得に使うコマンド | 任意。既定: `apachectl -t -D DUMP_INCLUDES` |

作成前の事前チェックでは、Apacheが読み込んでいる設定ファイル全体から同じ公開パス
（前方一致を含む）への転送設定を検出して作成を止めます。`OPBASE_AGENT_APACHE_PUBLISH_DIR`を
読み込むApacheの基本構成（`IncludeOptional`等）の導入手順は[D01_SETUP.md](D01_SETUP.md)
「Apacheの設定」を参照してください。

**プラグイン管理機能（プラグインの追加・更新・削除の反映）を使う場合**

| 設定項目 | 設定内容 | 備考 |
|---|---|---|
| `OPBASE_AGENT_BACKUP_DIR` | 反映前のバックアップ（DBのデータ・プラグイン構成）の保管先ディレクトリ（絶対パス） | 任意。未設定時は`/var/lib/opbase-agent/backup`。`opbase-agent`の起動時に、無ければ権限0700で作成します。相対パスを指定すると起動に失敗します。DBボリュームの使用量とプラグイン構成の合計に、余裕分（1GiB）を加えた空き容量が必要です |

## 認証コンポーネントの設定（auth.conf）

opbase本体と同じホストへ`--with-auth`で導入した認証コンポーネント（`opbase-auth`）の設定
ファイルです（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「install.shが行うこと」参照）。
配置先は`/etc/opbase-agent/auth.conf`で、変更後は`sudo systemctl restart opbase-auth`で
反映します。

| 設定項目 | 必須/任意 | 内容 |
|---|---|---|
| `OPBASE_AUTH_ALLOWED_GROUP` | 任意 | opbaseへのログインを許可するLinuxグループ。未設定・空の場合は`opbase-admin` |

### 認証コンポーネントの監視異常

opbase本体は30秒ごとに認証コンポーネントへの接続を確認し、接続できなくなった時に
「認証コンポーネントに接続できません（<理由>）」（warning）、復旧した時に
「認証コンポーネントへの接続が復旧しました」（info）を監視異常として記録します。理由と対処は
次のとおりです。

| 理由 | 主な原因・対処 |
|---|---|
| 認証コンポーネントの待ち受けが見つかりません。opbase-authが起動しているか確認してください | `opbase-auth`が停止している、または未導入。`systemctl status opbase-auth`で確認し、起動してください |
| 認証コンポーネントが接続を受け付けていません。opbase-authの状態を確認してください | ソケットは残っているが`opbase-auth`が応答していない。`systemctl restart opbase-auth`を試してください |
| 認証コンポーネントへの接続が許可されていません。ソケットの権限を確認してください | `/run/opbase-auth/`・`auth.sock`の権限が変更されている。`opbase-auth`を再起動すると作り直されます |
| 認証コンポーネントから一定時間内に応答がありません | `opbase-auth`の処理が滞っている。`journalctl -u opbase-auth`を確認してください |
| 認証コンポーネントから想定外の応答がありました（HTTP <番号>） | `opbase-auth`の内部エラー等。`journalctl -u opbase-auth`を確認してください |
| 認証コンポーネントへの接続中にエラーが発生しました | 上記以外。詳細は`docker compose logs app`に記録されます |

## イメージカタログ（opbase-image-catalog/）

新規インスタンス作成機能でバージョンタグの選択肢として使う、RDC
（redmine-docker-workspace-tool）のイメージ一覧を配置するディレクトリです。`docker-compose.yml`
で `app` サービスへ読み取り専用でbind mountされます。更新方法（cronでの定期更新）は
[D01_SETUP.md](D01_SETUP.md)「導入時に実施するその他運用設定」を参照してください。

```bash
# RDC本体（redmine-docker-workspace-tool）のクローン内で実行
bin/redmine-docker-workspace init --list-all --json > /path/to/redmine-opbase/opbase-image-catalog/list-all.json
```

opbaseは`list-all.json`のみを読み、選択肢の絞り込みはopbase独自の基準（新規作成画面の3段階
コントロール）で行います（`init --list --json`の出力はopbase側では使用しません。配置すること
自体は妨げませんが、無くても新規インスタンス作成機能には影響しません）。

未配置のままにもできます。その場合、新規インスタンス作成画面のバージョンタグ選択肢は
空（取得不可）として表示されます。
