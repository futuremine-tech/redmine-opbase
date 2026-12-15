# opbase本体のセットアップ

opbase本体（Web UI・バックエンド）のインストール手順です。各ホストへの`opbase-agent`の導入は
[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)を参照してください。

## 前提条件

| 要件 | 詳細 |
|------|------|
| OS | Docker および `docker compose` プラグインが利用可能なLinuxホスト |
| Apache | ブラウザから到達させるためのリバースプロキシに`httpd`（RHEL系）または`apache2`（Debian系）を使う場合、`mod_proxy` / `mod_proxy_http` / `mod_proxy_wstunnel` が有効になっている必要があります（後述「Apacheの設定」参照） |

opbaseへのログインには、opbaseを動かすホストのLinuxアカウントを使います。Redmineインスタンスが
1件も無い状態でも起動・ログインでき、監視対象のインスタンスは起動後に登録します。

opbaseはRedmine本体には一切手を加えません。

## インストール手順

1. リポジトリをクローンします。

   ```bash
   git clone <repository-url> redmine-opbase
   cd redmine-opbase
   ```

2. `opbase-agent`と認証コンポーネントを導入します（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)
   「インストール手順」参照）。

3. 必要に応じて、`opbase.cnf`のその他の項目を設定します（[D05_REFERENCE.md](D05_REFERENCE.md)
   「設定ファイル（opbase.cnf）」参照）。

4. opbaseを起動します。

   ```bash
   docker compose up -d
   ```

   各ホストで`journalctl -u opbase-agent`を実行し、`opbase-agent: connected to <OPBASE_URL>`と
   記録されていれば、`opbase-agent`が接続できています。`connection to <OPBASE_URL> failed`が
   繰り返し記録される場合は、表示された理由を確認して`agent.conf`（[D05_REFERENCE.md](D05_REFERENCE.md)
   「設定ファイル（agent.conf）」参照）を修正し、`opbase-agent`を再起動してください。

5. ブラウザでopbaseにアクセスし、ログインを許可したLinuxアカウント（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)
   「インストール手順」の手順5参照）でログインします（[D04_GUI_MANUAL.md](D04_GUI_MANUAL.md)
   「ログイン」参照）。opbaseは`127.0.0.1:38180`で待ち受けるため、ブラウザからアクセスするには
   後述「Apacheの設定」が必要です。

6. 監視の対象とするRedmineインスタンスを登録します（任意。後からいつでも追加できます）。

   - 新しく作る場合: opbaseの画面から作成します（[D04_GUI_MANUAL.md](D04_GUI_MANUAL.md)
     「新規インスタンス作成」参照）。作成したインスタンスは自動的に登録されます。
   - 既存のインスタンスを登録する場合: サンプルをコピーして編集し、opbaseを再起動します。
     設定内容はサンプル内のコメントと[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「host_idの注意点」を
     参照してください（ファイル名は任意、拡張子は`.yml`）。

     ```bash
     cp opbase-targets.d/opbase-targets.yml.sample opbase-targets.d/production.yml
     vi opbase-targets.d/production.yml
     docker compose restart app
     ```

## Apacheの設定

opbaseはホストへ `127.0.0.1:38180` のみで公開されます。ブラウザから、また別ホストへ導入した
`opbase-agent`から到達させるには、opbase自身のホストにリバースプロキシ（以下「基本構成」）を
設定してください。`opbase-agent`との通信はWeb UIと同じエンドポイント上のWebSocket
（`/ws/agent`）を使うため、通常のHTTPプロキシ設定に加えて`mod_proxy_wstunnel`によるWebSocket
Upgrade対応が必要です。

新規作成したインスタンスの公開設定（[D05_REFERENCE.md](D05_REFERENCE.md)「設定ファイル（agent.conf）」の
`OPBASE_AGENT_APACHE_PUBLISH_DIR`）は、`opbase-agent`が書き込む、インスタンスごとの
`ProxyPass`/`ProxyPassReverse`を記述した1ファイルのみです。この公開設定ファイルを読み込む設定は、
新規インスタンス作成機能を使う各ホストで、それぞれ用意します（opbase自身と同居するホストなら
下記の「基本構成」へ、別ホストなら「opbase-agentを別ホストで使う場合の追加構成」へ、それぞれ
組み込みます）。

### 基本構成（opbase自身のリバースプロキシ設定）

以下は、Rocky Linux等のRHEL系（`httpd`）で、公開設定の書き込み先を `/etc/httpd/conf.d/opbase.d`
とする場合の設定例です（`/etc/httpd/conf.d/` 配下の任意のファイル名で配置します）。
`mod_proxy` / `mod_proxy_http` / `mod_proxy_wstunnel` が有効になっている必要があります。

`opbase.cnf`（「インストール手順」の手順2・3参照）の`OPBASE_RELATIVE_URL_ROOT`でサブパス運用する場合の例として、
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

### プロキシ・独自CA証明書が必要な環境でのイメージビルド

イメージのビルド（`docker compose up -d`の初回、または`docker compose build`）はインターネット上の
パッケージレジストリへ接続します。社内プロキシ経由でしか接続できない環境、またはプロキシが
TLSインスペクション（通信の復号）を行う環境では、次の設定が必要です。

**プロキシの指定**

`docker compose`を実行するシェルのプロキシ環境変数（`HTTP_PROXY`・`HTTPS_PROXY`・
`NO_PROXY`と、その小文字版）が、そのままビルドに引き継がれます。設定済みであれば追加の作業は
不要です。未設定の変数はビルドに渡されません。

```bash
export HTTPS_PROXY=http://proxy.example.com:3128
export https_proxy=$HTTPS_PROXY
docker compose build
```

大文字と小文字の両方を設定する場合は、同じ値にしてください（値が異なると、いずれかの値に
そろえられます）。

**独自CA証明書の追加**

プロキシがTLSインスペクションを行い、独自のCA証明書で署名している場合は、そのCA証明書を
`app/extra-ca-certs/`へ配置してから、ビルドします。

- 形式はPEMで、1ファイルに1証明書とします。拡張子は`.crt`にしてください（これ以外の拡張子の
  ファイルは無視されます）。
- 複数のCA証明書を配置できます。すべて信頼されます。
- 配置した証明書はGitの管理対象外です（コミットされません）。
- 証明書を配置しない場合は、従来どおりの動作です。

```bash
cp /path/to/corp-proxy-ca.crt app/extra-ca-certs/
docker compose build
docker compose up -d
```

証明書を追加・変更・削除した場合は、`docker compose build`を再実行してください。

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
