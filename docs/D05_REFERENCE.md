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

認証委譲先Redmine・監視対象インスタンスの登録は `opbase.cnf` ではなく `opbase-targets.d/`
配下のレジストリファイルで行います（[D01_SETUP.md](D01_SETUP.md)「インストール手順」参照）。

ホストの公開アドレス・ポートを変更したい場合は、`docker-compose.yml` の `app` サービスの
`ports:` を直接編集してください。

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
