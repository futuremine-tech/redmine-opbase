# opbase-agentのセットアップ

Redmineインスタンスの稼働状況（稼働イメージ名・バージョン・稼働状態）を
取得するには、そのインスタンスが配置されたホストへ`opbase-agent`を導入する必要があります。

opbase-agentはsystemdのサービスとしてホストOS上へ直接インストールします（Dockerコンテナでは
ありません）。導入先のホストは、opbase本体と同一ホストの場合も、別ホスト（監視対象の
Redmineインスタンスが稼働する別サーバ）の場合も、導入が必要です。

opbase本体のセットアップは[D01_SETUP.md](D01_SETUP.md)を参照してください。本体のセットアップと
`opbase-agent`の導入は、別サーバ・別タイミングで行っても構いません。

## 前提条件

| 要件 | 詳細 |
|------|------|
| `git` | `git`コマンドが利用可能であること、およびGitHub（`https://github.com`）へHTTPSで到達できること。新規インスタンス作成機能のため、`install.sh`がRDC本体（`redmine-docker-workspace-tool`）を自動でgit cloneします |
| Python | **Python 3.11以上が導入されていること**（`python3`コマンド自体である必要はなく、`python3.11`・`python3.15`等のバージョン付きコマンドでも構いません）。`install.sh`は`python3`、続いて`PATH`上の`python3.N`をバージョンの新しい順に探し、3.11以上のものを自動的に選びます。ホストに3.11以上が1つも見つからない場合、`install.sh`実行時に導入方法の例を表示します |
| プロキシ | HTTPプロキシ経由でしか外部へ到達できない環境では、`sudo`経由でもプロキシの環境変数が引き継がれるよう設定してください（後述「プロキシ環境での導入」参照） |
| Apache | `httpd`（RHEL系）または`apache2`（Debian系）。新規インスタンス作成機能をこのホストで使う場合に必要です（後述「インストール手順」手順3参照）。設定例は[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」を参照してください |

## インストール手順

1. `agent/`ディレクトリを対象ホストへ配置します（このリポジトリを丸ごとcloneしてもかまいません）。
2. インストールスクリプトを実行します。

   ```bash
   cd agent
   sudo ./install.sh
   ```

   `/opt/opbase-agent/venv`へ専用venvを構築し、`/etc/opbase-agent/agent.conf`（未作成の場合は
   サンプルを配置）、systemdサービス`opbase-agent`を登録・有効化します。また、新規インスタンス
   作成機能でRDCコマンドを実行するため、RDC本体（`redmine-docker-workspace-tool`）を固定パス
   `/opt/opbase-agent/rdc-clone`へ、この`opbase-agent`の版が動作確認済みのバージョンで自動的に
   git cloneします（前述「前提条件」のgit・GitHub到達性が必要です）。

   自動で選ばれるもの以外のPythonを使う場合は、環境変数`PYTHON`で指定します。`sudo`は既定で
   環境変数を引き継がないため、`.bash_profile`等で`export`した`PYTHON`は`sudo ./install.sh`
   では使われません。次のように`sudo`の呼び出し自体に渡してください。

   ```bash
   sudo PYTHON=/usr/bin/python3.11 ./install.sh
   ```

   `/usr/local/bin`等に導入したPythonも、`sudo`の`secure_path`の設定によっては自動では
   見つからないことがあります。その場合も同じ方法で指定してください。

3. `/etc/opbase-agent/agent.conf`の`OPBASE_URL`・`OPBASE_AGENT_SHARED_SECRET`を設定します。

   ### OPBASE_URL・共有シークレットの自動設定（推奨）

   登録ツールを使うと、これらの値を両方のファイルへ手作業で書き写す必要がなくなります。

   1. opbase本体のホストで、登録ツールを起動します（`docker compose`不要、Python標準ライブラリ
      のみで動作します。`opbase.cnf`が未作成の状態でも、既に稼働中の状態でも実行できます）。

      ```bash
      cd redmine-opbase   # opbase本体のリポジトリ
      python3 tools/register.py
      ```

      既定では全インターフェースのポート`38380`で、1ホスト分の登録を待ち受けます
      （`--listen-port`で変更可）。opbaseの公開ポートが既定の80番以外の場合は`--port`で、
      算出される`OPBASE_URL`自体が実態と合わない場合（ホスト名・NAT越し等）は`--opbase-url`で
      明示的に上書きしてください。**登録ツールが自動算出する`OPBASE_URL`は常に`ws://`
      （非TLS）です。**[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」のようにリバースプロキシで
      TLS終端する構成（`wss://`でアクセスする場合）は、必ず`--opbase-url`で完全なURL
      （例: `--opbase-url wss://ops.example.com/opbase/ws/agent`）を明示的に指定してください。

   2. `opbase-agent`を導入するホストで、手順2の`install.sh`実行時に`--register`を指定します
      （まだ導入していない場合はそのまま、導入済みの場合は再実行してください）。

      ```bash
      sudo ./install.sh --register <opbase本体のホスト>:38380
      ```

      agentが自己申告するホスト識別子（hostname）を上書きしたい場合は、`--hostname-override`も
      併せて指定してください（後述「host_idの注意点」参照）。

      ```bash
      sudo ./install.sh --register <opbase本体のホスト>:38380 --hostname-override <name>
      ```

   3. 登録ツール側に接続元の情報（接続元IP・自己申告hostname）が表示されるので、内容を確認して
      `y`を入力すると承認されます。承認すると、`opbase.cnf`の`OPBASE_AGENT_SHARED_SECRET`
      （既存値があればそれを再利用し、無ければ新規生成）、および`agent.conf`の`OPBASE_URL`・
      `OPBASE_AGENT_SHARED_SECRET`（`--hostname-override`指定時は`OPBASE_AGENT_HOSTNAME_OVERRIDE`
      も）が自動的に書き込まれ、`opbase-agent`が自動的に再起動されます。登録ツールは1件処理すると
      終了するため、複数ホストを登録する場合はホストごとに手順1から繰り返してください。

      新しい共有シークレットを生成した場合、opbaseが既に稼働中であれば、有効にするため
      `docker compose up -d`を実行してください（登録ツールの出力にも案内が表示されます）。

      登録ツール・`install.sh`間の通信は、LAN内等の信頼できるネットワークでの利用を前提とした
      非TLS（`http`/`ws`）通信です。WAN越しの運用は想定していません。

   ### 手動設定

   登録ツールを使わない場合は、以下を手動で設定してください。

   **必須設定**

   | 設定項目 | 設定内容 | 備考 |
   |---|---|---|
   | `OPBASE_URL` | opbaseのWebSocketエンドポイント（例: `wss://ops.example.com/opbase/ws/agent`） | `opbase-agent`をopbaseと別ホストへ導入する場合、**必ずリバースプロキシ経由のURLを指定してください**。opbaseは`127.0.0.1:38180`でのみ公開されており（[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」参照）、`ws://<opbaseホスト>:38180/...`のように直接指定するとTCP接続タイムアウトで失敗します。リバースプロキシ側に`/opbase/ws/agent`（`OPBASE_RELATIVE_URL_ROOT`未設定の場合は`/ws/agent`）宛のWebSocket用`ProxyPass`が無いと、ログに「server rejected WebSocket connection: HTTP 200」と表示されて接続できません |
   | `OPBASE_AGENT_SHARED_SECRET` | `opbase.cnf`と同じ値 | — |

   **新規インスタンス作成機能をこのホストで使う場合**（使わないホストでは設定不要です）

   | 設定項目 | 設定内容 | 備考 |
   |---|---|---|
   | `OPBASE_AGENT_PUBLIC_HOST` | このホストの外部公開用ホスト名/IP | いずれか一方でも未設定のホストは、新規作成画面の対象ホスト選択肢に表示されません |
   | `OPBASE_AGENT_WORKSPACE_DIR` | 新規ワークスペースの作成先ベースディレクトリ | 同上 |
   | `OPBASE_AGENT_PUBLIC_SCHEME` | 登録されるURLのスキーム（`http`または`https`） | 任意。未設定時は`http` |
   | `OPBASE_AGENT_APACHE_PUBLISH_DIR` | 公開設定ファイルの書き込み先ディレクトリ（絶対パス） | Apache側の基本構成で読み込み対象としているディレクトリと一致させること。相対パスを指定すると`opbase-agent`の起動に失敗します |
   | `OPBASE_AGENT_APACHE_CONFIGTEST_CMD`／`OPBASE_AGENT_APACHE_RELOAD_CMD` | 構文検証・reloadに使うコマンド | 任意。未設定時はRocky Linux等のRHEL系`httpd`向けの既定値を使います |
   | `OPBASE_AGENT_APACHE_INCLUDES_CMD` | 設定ファイルの一覧の取得に使うコマンド | 任意。既定: `apachectl -t -D DUMP_INCLUDES` |

   **プラグイン管理機能（プラグインの追加・更新・削除の反映）を使う場合**

   | 設定項目 | 設定内容 | 備考 |
   |---|---|---|
   | `OPBASE_AGENT_BACKUP_DIR` | 反映前のバックアップ（DBのデータ・プラグイン構成）の保管先ディレクトリ（絶対パス） | 任意。未設定時は`/var/lib/opbase-agent/backup`。`opbase-agent`の起動時に、無ければ権限0700で作成します。相対パスを指定すると起動に失敗します。DBボリュームの使用量とプラグイン構成の合計に、余裕分（1GiB）を加えた空き容量が必要です |

   作成前の事前チェックでは、Apacheが読み込んでいる設定ファイル全体から同じ公開パス
   （前方一致を含む）への転送設定を検出して作成を止めます。`OPBASE_AGENT_APACHE_PUBLISH_DIR`を
   読み込むApacheの基本構成（`IncludeOptional`等）の導入手順は[D01_SETUP.md](D01_SETUP.md)
   「Apacheの設定」を参照してください。

4. サービスを起動します（自動設定を使った場合、登録完了時に`install.sh`が自動的に再起動
   しているため、この手順は不要です）。

   ```bash
   sudo systemctl restart opbase-agent
   sudo systemctl status opbase-agent
   ```

   `active (running)`であることは、プロセスが起動していることの確認にしかなりません。
   `opbase-agent`はopbaseへの接続に失敗してもプロセス自体は終了せず、指数バックオフで接続を
   再試行し続けるため、`status`だけでは接続が実際に成功したかどうかは分かりません。接続の
   確認方法は[D01_SETUP.md](D01_SETUP.md)「opbaseを起動します」を参照してください
   （opbaseが起動済みであることが前提です）。

   接続が確立すると、opbaseが対象ファイル（`opbase-targets.d/`配下の`.yml`）へ、稼働イメージ名・
   バージョン等の情報を既存のコメント・キー順序を保持したまま自動的に書き戻すようになります。

## プロキシ環境での導入

`install.sh`は、実行環境の構築時に`pip install`でPythonパッケージを、RDC本体の取得時に
`git clone`でGitHubからソースを取得します。HTTPプロキシ経由でしか外部へ到達できない環境では、
これらがプロキシの環境変数（`http_proxy`・`https_proxy`等）を参照できる必要があります。

`sudo`は既定で環境変数を引き継がない（`env_reset`）ため、ログインシェルでプロキシの環境変数を
`export`していても、`sudo ./install.sh`ではプロキシが使われず、取得に失敗します。プロキシの
環境変数を`sudo`経由でも引き継ぐよう、以下の手順でsudoersに設定を追加してください。

1. `visudo`で設定ファイルを新規作成します（構文誤りがあると保存時に検出されます）。

   ```bash
   sudo visudo -f /etc/sudoers.d/proxy-env
   ```

2. 次の1行を記述して保存します。

   ```text
   Defaults env_keep += "http_proxy https_proxy HTTP_PROXY HTTPS_PROXY no_proxy NO_PROXY"
   ```

3. 設定は保存した時点で以降の`sudo`実行に反映されます（再起動等は不要です）。プロキシの環境
   変数を`export`したシェルで、引き継がれていることを確認します。

   ```bash
   sudo env | grep -i _proxy
   ```

   `http_proxy`等が表示されれば設定は完了です。その後、通常どおり`sudo ./install.sh`を実行して
   ください。

`install.sh`はsudoersの設定を変更しません。上記の設定はホストの管理者が行ってください。

## host_idの注意点

`opbase-agent`は異常終了時・ホスト再起動後も自動的に再起動されます（systemdによる自動再起動）。
`opbase-targets.d/`の`host_id`は、このホストの`hostname`コマンドの結果（`agent.conf`の
`OPBASE_AGENT_HOSTNAME_OVERRIDE`で上書きした場合はその値）と必ず一致させてください（一致しないと、
どのエージェントがどのホストのものかopbase側で正しく対応づけられません）。登録ツールを使う場合は、
`install.sh`実行時の`--hostname-override`指定がそのまま`agent.conf`の
`OPBASE_AGENT_HOSTNAME_OVERRIDE`へ反映されます（前述「OPBASE_URL・共有シークレットの自動設定」
参照）。

導入後の設定変更・更新の方法は[D03_OPERATIONS.md](D03_OPERATIONS.md)「opbase-agentの運用」を
参照してください。
