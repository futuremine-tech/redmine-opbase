# opbase-agentおよび認証コンポーネントのセットアップ

| コンポーネント | 役割 | 導入するホスト |
|---|---|---|
| `opbase-agent` | Redmineインスタンスの稼働状況をopbaseへ送り、opbaseからの操作（新規インスタンス作成・プラグインの反映等）をそのホストで実行します | opbase本体のホスト、および監視対象のRedmineインスタンスが動く各ホスト |
| 認証コンポーネント（`opbase-auth`） | opbaseへのログインを、ホストのLinuxアカウントで判定します | opbase本体のホストのみ |

どちらも同じ`install.sh`で、systemdのサービスとしてホストOSへ直接導入します（Dockerコンテナでは
ありません）。認証コンポーネントは`--with-auth`を指定したときだけ導入されます。

## 前提条件

| 要件 | 詳細 |
|------|------|
| `git` | `git`コマンドが利用可能であること、およびGitHub（`https://github.com`）へHTTPSで到達できること。新規インスタンス作成機能のため、`install.sh`がRDC本体（`redmine-docker-workspace-tool`）を自動でgit cloneします |
| Python | **Python 3.11以上が導入されていること**（`python3`コマンド自体である必要はなく、`python3.11`・`python3.15`等のバージョン付きコマンドでも構いません）。`install.sh`は`python3`、続いて`PATH`上の`python3.N`をバージョンの新しい順に探し、3.11以上のものを自動的に選びます。ホストに3.11以上が1つも見つからない場合、`install.sh`実行時に導入方法の例を表示します |
| プロキシ | HTTPプロキシ経由でしか外部へ到達できない環境では、`sudo`経由でもプロキシの環境変数が引き継がれるよう設定してください（後述「プロキシ環境での導入」参照） |
| PAM | `--with-auth`を指定する場合（opbase本体と同じホスト）、`/etc/pam.d/system-auth`（RHEL系）または`/etc/pam.d/common-auth`（Debian系）があること。どちらも無いホストでは、`install.sh`は認証コンポーネントを導入せずに終了します |
| Apache | `httpd`（RHEL系）または`apache2`（Debian系）。新規インスタンス作成機能をこのホストで使う場合に必要です（[D05_REFERENCE.md](D05_REFERENCE.md)「設定ファイル（agent.conf）」参照）。設定例は[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」を参照してください |

## インストール手順

- この手順では2つのターミナルを使います。opbase本体のホストのターミナルを「opbase側端末」、
  `opbase-agent`を導入するホストのターミナルを「agent側端末」と呼びます。
- opbase本体のホストに導入する場合（認証コンポーネントは必ずopbase本体と同じホストに導入します）は、
  同じホストで2つのターミナルを開きます。
- opbase本体と別のホストに`opbase-agent`だけを導入する場合は、それぞれのホストのターミナルを使います。

| 手順 | opbase側端末 | agent側端末 |
|---|---|---|
| 1. 準備 | — | リポジトリをcloneし、`agent/`へ移動します<br>`git clone <repository-url> redmine-opbase`<br>`cd redmine-opbase/agent`<br>（opbase本体のホストでは、clone済みのリポジトリで`cd agent`のみ） |
| 2. 登録ツールの起動 | opbase本体のリポジトリで実行します<br>`python3 tools/register.py`<br>（サブパスで公開する場合: `python3 tools/register.py --relative-url-root /opbase`） | — |
| 3. install.shの実行 | — | opbase本体のホスト:<br>`sudo ./install.sh --with-auth --register 127.0.0.1:38380`<br>それ以外のホスト:<br>`sudo ./install.sh --register <opbase本体のホスト>:38380` |
| 4. 承認 | 接続元のホストが表示されたら、内容を確認して**120秒以内に**`y`を入力します | 登録結果が表示され、`opbase-agent`が自動的に再起動します |
| 5. ログインの許可<br>（opbase本体のホストのみ） | `sudo usermod -aG opbase-admin <ユーザー名>` | — |
| 6. 起動の確認 | — | `sudo systemctl status opbase-agent` |

各手順の補足:

- **手順2**: 登録ツールは、opbaseと`opbase-agent`の間で一致させる必要がある設定（共有シークレット・
  接続先のURL）を、両方の設定ファイルへ自動で書き込みます。公開ポートが80番以外の場合や、`https`
  （`wss`）で公開している場合は、オプションの指定が必要です（後述「登録ツールのオプション」参照）。
- **手順3**: `install.sh`のオプションは次のとおりです。

  | オプション | 指定する場合 |
  |---|---|
  | `--with-auth` | opbase本体のホスト（**必須**） |
  | `--register <opbase本体のホスト>:38380` | 登録ツールで設定を自動で書き込む場合 |
  | `--hostname-override <name>` | このホストの識別子を`hostname`コマンドの結果以外にする場合。`--register`と併せて指定します（後述「host_idの注意点」参照） |

- **手順4**:
  - 120秒を過ぎてしまった場合は、手順2からやり直してください。
  - 画面に`docker compose up -d`の実行を求める案内が表示された場合は、opbase側端末で実行してください。
  - 複数のホストに導入する場合は、ホストごとに手順2から繰り返してください。
- **手順5**: opbaseにログインできるのは、許可グループ（既定: `opbase-admin`。手順3で作成されます）に
  属するLinuxアカウントです。ログインできるユーザーを後から追加する場合も、同じコマンドで許可
  グループへ追加します。
- **手順6**: `active (running)`でも、opbaseへ接続できているとは限りません。接続できたかどうかは、
  opbaseを起動した後に確認します（[D01_SETUP.md](D01_SETUP.md)「opbaseを起動します」参照）。

### 登録ツールを使わない場合

手順2・4は不要です。手順3で`--register`を付けずに`install.sh`を実行し、次の値を手動で設定して
から、`sudo systemctl restart opbase-agent`を実行してください。

- `opbase.cnf`の`OPBASE_AGENT_SHARED_SECRET`（任意の文字列。`opbase.cnf`が無い場合は`opbase.cnf.sample`をコピーして作成します）
- `/etc/opbase-agent/agent.conf`の`OPBASE_AGENT_SHARED_SECRET`（`opbase.cnf`と同じ値）と`OPBASE_URL`

設定項目の詳細は[D05_REFERENCE.md](D05_REFERENCE.md)「設定ファイル（agent.conf）」を参照してください。

### 新規インスタンス作成・プラグイン管理を使う場合

これらの機能を使うホストでは、`/etc/opbase-agent/agent.conf`に追加の設定が必要です
（[D05_REFERENCE.md](D05_REFERENCE.md)「設定ファイル（agent.conf）」参照）。設定後は
`sudo systemctl restart opbase-agent`を実行してください。

## インストールの補足

### 登録ツールのオプション

| オプション | 指定する場合 |
|---|---|
| `--relative-url-root <パス>` | opbaseをサブパス（例: `/opbase`）で公開する場合。`opbase.cnf`の`OPBASE_RELATIVE_URL_ROOT`にも同じ値が書き込まれます |
| `--port <番号>` | opbaseの公開ポートが80番以外の場合 |
| `--opbase-url <URL>` | 接続先のURLを丸ごと指定する場合。`https`（`wss`）で公開している場合（例: `--opbase-url wss://ops.example.com/opbase/ws/agent`）、IPアドレスではなくホスト名で接続させたい場合等 |
| `--listen-port <番号>` | 登録ツールが待ち受けるポート（既定: `38380`）を変える場合。`install.sh`の`--register`にも同じ番号を指定します |

登録ツールが自動で書き込む接続先のURLは、`ws://<opbase本体のIPアドレス><サブパス>/ws/agent`
です。登録ツールと`install.sh`の間の通信は暗号化されないため、LAN内等の信頼できるネットワークで
使ってください。

### install.shが行うこと

- 専用のPython実行環境（`/opt/opbase-agent/venv`）の構築
- 設定ファイル`/etc/opbase-agent/agent.conf`の配置（無い場合のみ）
- systemdサービス`opbase-agent`の登録・起動
- 新規インスタンス作成で使うRDC本体（`redmine-docker-workspace-tool`）の取得
  （`/opt/opbase-agent/rdc-clone`）
- `--with-auth`指定時: 認証コンポーネントの設定ファイル（`/etc/opbase-agent/auth.conf`）・
  許可グループ（既定: `opbase-admin`）・PAM設定（`/etc/pam.d/opbase`）の用意（いずれも無い場合
  のみ）と、systemdサービス`opbase-auth`の登録・起動

導入済みのホストで再実行すると、更新として動作します。一度`--with-auth`で導入したホストでは、
以後`--with-auth`を付けなくても認証コンポーネントも更新されます。認証コンポーネントの運用は
[D03_OPERATIONS.md](D03_OPERATIONS.md)「認証コンポーネント（opbase-auth）の運用」を参照して
ください。

### 自動で見つからないPythonを使う場合

`install.sh`は、`sudo`実行時の`PATH`（RHEL系の既定では`/usr/bin`等）から3.11以上のPythonを自動で
選びます。ソースからビルドして`/usr/local/bin`に導入したPythonや、pyenv等で導入したPythonは
自動では見つからないため、`sudo`の呼び出しに環境変数`PYTHON`でパスを渡してください（`export`
しただけでは`sudo`に引き継がれません）。

```bash
sudo PYTHON=/usr/local/bin/python3.12 ./install.sh
```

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

監視対象のインスタンスを`opbase-targets.d/`へ手作業で登録するとき（[D01_SETUP.md](D01_SETUP.md)
「インストール手順」の手順6）は、`host_id`に、そのインスタンスが動くホストで`hostname`コマンドを
実行した結果を指定してください。一致しないと、opbaseはそのインスタンスの稼働状況を取得できません
（opbaseの画面から新規作成したインスタンスは自動で登録されるため、この作業は不要です）。

`hostname`コマンドの結果とは別の名前でホストを識別したい場合は、インストール手順の手順3で
`--hostname-override <名前>`を指定します。`opbase-targets.d/`の`host_id`には、ここで指定した
同じ名前を使用してください。

導入後の設定変更・更新の方法は[D03_OPERATIONS.md](D03_OPERATIONS.md)「opbase-agentの運用」を
参照してください。
