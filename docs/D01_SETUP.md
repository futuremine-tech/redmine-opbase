# opbase本体のセットアップ

opbase本体（Web UI・バックエンド）のインストール手順です。各ホストへの`opbase-agent`の導入は
[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)を参照してください。

## 前提条件

| 要件 | 詳細 |
|------|------|
| OS | Docker および `docker compose` プラグインが利用可能なLinuxホスト |
| Apache | ブラウザから到達させるためのリバースプロキシに`httpd`（RHEL系）または`apache2`（Debian系）を使う場合、`mod_proxy` / `mod_proxy_http` / `mod_proxy_wstunnel` が有効になっている必要があります（後述「Apacheの設定」参照） |

認証委譲先とするRedmineインスタンス（既存のものを使う場合も、新規に構築する場合も）については、
後述「インストール手順」の中で案内します。

opbaseはRedmine本体には一切手を加えません（REST API / BASIC認証によるアクセスのみ）。

## インストール手順

1. リポジトリをクローンします。

   ```bash
   git clone <repository-url> redmine-opbase
   cd redmine-opbase
   ```

2. 設定ファイルを用意します。

   ```bash
   cp opbase.cnf.sample opbase.cnf
   ```

   `opbase.cnf`に各種設定を行います。`opbase.cnf.sample`のコメントに必須・任意の区別と
   設定内容が書かれています（詳細は[D05_REFERENCE.md](D05_REFERENCE.md)を参照してください）。

   必須設定の`OPBASE_AGENT_SHARED_SECRET`は、この時点で手動設定しなくても構いません。
   次の手順3で`opbase-agent`を導入する際、登録ツールを使うと自動生成・自動反映できます
   （[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「OPBASE_URL・共有シークレットの自動設定」参照）。

3. 対象インスタンスが配置される各ホストへ `opbase-agent` を導入します
   （[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)参照）。`opbase-agent` は、opbase自身と同一ホスト
   であっても別途導入が必要です。まだ登録できるRedmineインスタンスが無い場合に備え、次の手順の
   前にここで導入しておきます（`opbase-agent`の導入時に自動でcloneされるRDCを、次の手順で
   使えるようにするためです）。

4. 監視・認証委譲の対象とするRedmineインスタンスを登録します。

   まだ登録できるRedmineインスタンスが無い場合は、前手順で導入したホストの
   `/opt/opbase-agent/rdc-clone`（`opbase-agent`導入時に自動でcloneされたRDC本体）を使って、
   新規に構築してください。

   ```bash
   /opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace auto --target /srv/redmine-workspace --redmine 6.0.3 --fresh-db
   ```

   既存のRedmineインスタンスを使う場合も、新規に構築した場合も、登録の前に次の2点を確認して
   ください。

   - **対象Redmineの管理 > 設定 > API で「RESTによるWebサービスを有効にする」が必ずONになって
     いること**（OFFのままだと、正しい認証情報でもopbaseからは常に「ユーザー名またはパスワード
     が正しくありません」と表示されます。ブラウザからの通常ログインとは別設定のため見落としやすい
     点です）
   - is_admin権限を持つアカウントを保有していること

   確認できたら、以下の手順で登録します。

   ```bash
   cp opbase-targets.d/opbase-targets.yml.sample opbase-targets.d/primary.yml
   ```

   `opbase-targets.d/primary.yml` を編集し、`display_name`・`host_id`・
   `workspace_path`・`url`（あなた自身がブラウザでこのRedmineへアクセスする際のURLを
   そのまま入力。opbaseは常にこのURLをそのまま接続先として使います）を
   設定し、`auth_delegation: "primary"` を指定します（`primary` は必ず1件登録してください）。
   他にも監視したいインスタンスがあれば、同様にファイルを追加してください。詳しくは
   `opbase-targets.d/opbase-targets.yml.sample` を参照してください。

5. opbaseを起動します。

   ```bash
   docker compose up -d
   ```

   初回起動時、Grafanaの初期セットアップ（service account token発行・admin passwordのローテー
   ション）が自動的に行われます。利用者が別途手順を実行する必要はありません。

   手順3で導入した各ホストの`opbase-agent`が実際に接続できているか、`journalctl -u opbase-agent`
   で確認してください。

   - 成功時: `opbase-agent: connected to <OPBASE_URL>`
   - 失敗時（再試行中）: `opbase-agent: connection to <OPBASE_URL> failed (...), retrying in ...s`
     が繰り返し記録されます。表示された理由（接続先・認証等）を確認し、`agent.conf`
     （[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)参照）を修正して`opbase-agent`を再起動してください。

6. 既定では `http://127.0.0.1:38180` でアプリが待ち受けます（ブラウザからアクセスする場合は
   後述の「Apacheの設定」を参照してください）。

## Apacheの設定

opbaseはホストへ `127.0.0.1:38180` のみで公開されます。ブラウザから、また別ホストへ導入した
`opbase-agent`から到達させるには、opbase自身のホストにリバースプロキシ（以下「基本構成」）を
設定してください。`opbase-agent`との通信はWeb UIと同じエンドポイント上のWebSocket
（`/ws/agent`）を使うため、通常のHTTPプロキシ設定に加えて`mod_proxy_wstunnel`によるWebSocket
Upgrade対応が必要です。

新規作成したインスタンスの公開設定（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)の
`OPBASE_AGENT_APACHE_PUBLISH_DIR`）は、`opbase-agent`が書き込む、インスタンスごとの
`ProxyPass`/`ProxyPassReverse`を記述した1ファイルのみです。この公開設定ファイルを読み込む設定は、
新規インスタンス作成機能を使う各ホストで、それぞれ用意します（opbase自身と同居するホストなら
下記の「基本構成」へ、別ホストなら「opbase-agentを別ホストで使う場合の追加構成」へ、それぞれ
組み込みます）。

### 基本構成（opbase自身のリバースプロキシ設定）

以下は、Rocky Linux等のRHEL系（`httpd`）で、公開設定の書き込み先を `/etc/httpd/conf.d/opbase.d`
とする場合の設定例です（`/etc/httpd/conf.d/` 配下の任意のファイル名で配置します）。
`mod_proxy` / `mod_proxy_http` / `mod_proxy_wstunnel` が有効になっている必要があります。

`opbase.cnf`（手順2参照）の`OPBASE_RELATIVE_URL_ROOT`でサブパス運用する場合の例として、
以下では`/opbase`を使用しています。ルート運用する場合（`OPBASE_RELATIVE_URL_ROOT`を未設定の
ままにする場合）は、設定例中の`/opbase`を`/`に読み替えてください。

```apache
# サーバ全体の停止タイムアウト（<VirtualHost>の外に書くこと）。opbase-agentとの/ws/agent接続は
# 長時間張られたままのWebSocketのため、既定値（多くのディストリビューションで90秒）のままだと
# Apacheの再起動・停止がこの接続の終了を待ち続けてブロックすることがある。
GracefulShutdownTimeout 10

<VirtualHost *:80>
    ServerName ops.example.com
    ProxyRequests Off
    ProxyPreserveHost On

    # 公開設定ファイルの読み込み対象。agent.confのOPBASE_AGENT_APACHE_PUBLISH_DIRと
    # 同じディレクトリを指すこと（公開設定を自動化しない場合は不要）。
    IncludeOptional conf.d/opbase.d/*.conf

    # opbase-agentからのWebSocket接続（/ws/agent）はUpgradeヘッダを転送する専用設定が必要。
    # より具体的なパスを先に、短い/opbaseを後に書くこと。
    ProxyPass        /opbase/ws/agent ws://127.0.0.1:38180/opbase/ws/agent
    ProxyPassReverse /opbase/ws/agent ws://127.0.0.1:38180/opbase/ws/agent

    # Grafana Live（自動更新に使うWebSocket）も同様の理由で個別に記述する
    ProxyPass        /opbase/grafana/api/live/ws ws://127.0.0.1:38180/opbase/grafana/api/live/ws
    ProxyPassReverse /opbase/grafana/api/live/ws ws://127.0.0.1:38180/opbase/grafana/api/live/ws

    ProxyPass        /opbase http://127.0.0.1:38180/opbase
    ProxyPassReverse /opbase http://127.0.0.1:38180/opbase
</VirtualHost>
```

`GracefulShutdownTimeout`はサーバ全体（`<VirtualHost>`の外）に効く設定のため、同じApache上で
リバースプロキシしているRedmine自身の通信にも等しく適用されます。設定した秒数を超えて
張られ続ける長時間接続（大容量ファイルの長時間アップロード/ダウンロード、long-pollingや
WebSocketを使うプラグイン等）がRedmine側にある場合は、Apacheの`restart`/`stop`時にそれらも
強制的に切断される可能性がある点に注意してください。`opbase-agent`による公開設定の反映は
`systemctl reload httpd`（RHEL系では`httpd -k graceful`）によるgracefulなreloadで行うため、
`GracefulShutdownTimeout`の影響は受けません。

**`<Location>`でラップせず、`ProxyPass`/`ProxyPassReverse`を直接記述してください。**
`<Location>`でラップすると、Apache側のルーティング優先順位の仕様により、より短い`/opbase`側の
`<Location>`に転送が負けてしまい、`/ws/agent`宛のリクエストがWebSocket Upgradeされず
opbaseのSPA画面がそのまま返ってくることがあります（Apache 2.4.37環境で実機確認済み）。
`ProxyPass`を直接記述する書き方であれば、より具体的なパスを先に書くことで期待通り優先されます。

公開設定の導入手順は以下のとおりです。

1. 公開設定の書き込み先ディレクトリを作成します（`opbase-agent`はroot権限で動作するため、
   所有者・権限は既定のままでかまいません）。

   ```bash
   sudo mkdir -p /etc/httpd/conf.d/opbase.d
   ```

2. 上記の基本構成を配置します。`IncludeOptional`の相対パスは`ServerRoot`（RHEL系では
   `/etc/httpd`）からの相対です。`agent.conf`の`OPBASE_AGENT_APACHE_PUBLISH_DIR`には、同じ
   ディレクトリを絶対パスで指定します。
3. 構文を確認してから反映します。

   ```bash
   sudo apachectl configtest
   sudo systemctl reload httpd
   ```

4. Apacheが書き込み先ディレクトリを実際に読み込んでいることを確認します。作成前の事前チェック
   は、このコマンドで列挙される設定ファイルから同じ公開パスへの転送設定を探すため、ここで
   読み込まれていないと重複を検出できません（ディレクトリが空のうちは、ファイルが作成された
   後に表示されます）。

   ```bash
   sudo apachectl -t -D DUMP_INCLUDES
   ```

5. `/etc/opbase-agent/agent.conf`へ`OPBASE_AGENT_APACHE_PUBLISH_DIR=/etc/httpd/conf.d/opbase.d`を
   設定し、`sudo systemctl restart opbase-agent`で再起動します。

公開設定ファイルの名前は、作成時に指定した`relative-url-root`の末尾のディレクトリ名に`.conf`を
付けたものです（例: `/redmine7` → `redmine7.conf`）。

Debian系（`apache2`）では、設定ファイルの配置先を`/etc/apache2/sites-available/`
（`a2ensite`で有効化）、書き込み先を`/etc/apache2/opbase.d`等に、モジュールの有効化を
`sudo a2enmod proxy proxy_http proxy_wstunnel`に、`apachectl`を`apache2ctl`に読み替え、
`agent.conf`の`OPBASE_AGENT_APACHE_CONFIGTEST_CMD`・`OPBASE_AGENT_APACHE_RELOAD_CMD`・
`OPBASE_AGENT_APACHE_INCLUDES_CMD`を環境に合わせて設定してください。

### opbase-agentを別ホストで使う場合の追加構成

opbase自身と同居しないホストで新規インスタンス作成機能を使う場合は、そのホストにも
以下の最小構成を用意します（opbase自身の「基本構成」とは別に、該当する
ホストごとに必要です）。opbase自身へのリバースプロキシ設定（`/opbase`・`/opbase/ws/agent`・
`/opbase/grafana/...`への`ProxyPass`）、および`GracefulShutdownTimeout`（opbase-agentの長時間
WebSocket接続対策）は、このホストには不要です。最小構成は以下のとおりです。

```apache
<VirtualHost *:80>
    ServerName <このホストの公開用ホスト名>
    ProxyRequests Off
    ProxyPreserveHost On

    IncludeOptional conf.d/opbase.d/*.conf
</VirtualHost>
```

公開設定の書き込み先ディレクトリの作成・構文確認・反映・`agent.conf`への設定は、上記
「基本構成（opbase自身のリバースプロキシ設定）」の「公開設定の導入手順」と同じです。

### https化する場合

TLSの終端・証明書の管理はopbaseの対象外です。`opbase-agent`が書き込む公開設定は、https化する
場合も常にhttp（`http://127.0.0.1:<ポート>`）への転送のままでかまいません。どちらの方式でも、
登録されるURLをhttpsにするため`agent.conf`へ`OPBASE_AGENT_PUBLIC_SCHEME=https`を設定し、
`OPBASE_URL`は`wss://`で始まるURLにしてください。

**基本構成のvhostで終端する場合**（`mod_ssl`・`mod_headers`が必要）: `<VirtualHost *:443>`に
証明書の設定と`X-Forwarded-Proto`ヘッダの付与を加えます。Redmineがリダイレクト先のURLを
httpsで組み立てるために、このヘッダが必要です。

```apache
<VirtualHost *:80>
    ServerName ops.example.com
    Redirect permanent / https://ops.example.com/
</VirtualHost>

<VirtualHost *:443>
    ServerName ops.example.com
    SSLEngine on
    SSLCertificateFile    /etc/pki/tls/certs/ops.example.com.crt
    SSLCertificateKeyFile /etc/pki/tls/private/ops.example.com.key

    RequestHeader set X-Forwarded-Proto "https"
    ProxyRequests Off
    ProxyPreserveHost On

    IncludeOptional conf.d/opbase.d/*.conf
    # 以下、opbase自身のProxyPass/ProxyPassReverseは「基本構成」の例と同じ
</VirtualHost>
```

**外側（ロードバランサ等）で終端する場合**: Apacheは「基本構成」の`<VirtualHost *:80>`の
まま使います。外側が付与する`X-Forwarded-Proto`を、Apache側で`RequestHeader`等により
上書きしないでください。

## 導入時に実施するその他運用設定

以下の項目は必要に応じて実施してください。

### イベント監視の無視パターン

`opbase-event-ignore-patterns.yml`は、運用イベント監視機能がシステムログ・Redmineログの異常を
検知する際に「無視してよいノイズ」を除外するための設定ファイルです。

```bash
cp opbase-event-ignore-patterns.yml.sample opbase-event-ignore-patterns.yml
```

用意しなくても動作しますが、その場合は無視パターンが一切適用されず、ノイズが多く記録される
可能性があります。カスタマイズ方法は[D03_OPERATIONS.md](D03_OPERATIONS.md)
「イベント監視の調整」を参照してください。

### イメージカタログの取得

新規インスタンス作成機能のバージョンタグ選択肢（[D04_GUI_MANUAL.md](D04_GUI_MANUAL.md)参照）に
使う一覧ファイルです。

```bash
/opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace init --list-all --json > /path/to/redmine-opbase/opbase-image-catalog/list-all.json
```

ファイルの形式・opbase側の利用方法は[D05_REFERENCE.md](D05_REFERENCE.md)
「イメージカタログ」を参照してください。

opbase自身は自動更新の仕組みを持たないため、継続的に最新のタグを選択肢へ反映したい場合は、
上記コマンドを`cron`等で定期的に実行してください。

```cron
# 例: opbase-agent導入時に自動cloneされたRDCを使い、毎日04:00に更新
0 4 * * * /opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace init --list-all --json > /path/to/redmine-opbase/opbase-image-catalog/list-all.json
```
