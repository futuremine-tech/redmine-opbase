# 導入後の運用・保守

opbase本体・`opbase-agent`導入後の、日常的な運用・保守をまとめます。GUIの操作方法は
[D04_GUI_MANUAL.md](D04_GUI_MANUAL.md)を参照してください。

## opbase本体の運用

### 設定変更時の反映方法

`opbase.cnf`を変更した場合は、`docker compose`で再起動してください。

```bash
docker compose restart
```

`opbase-event-ignore-patterns.yml`は例外で、backendが5分ごとにファイルの変更を検知するため、
再起動は不要です（詳細は後述「イベント監視の調整」参照）。

### opbaseのバージョンアップの場合

新しいバージョンを取得（`git pull`等）した後、再ビルド・再起動してください。

```bash
docker compose up -d --build
```

バージョンアップが必要かどうか判断に迷う場合も、このコマンドは再実行して問題ありません。

## opbase-agentの運用

### 設定変更時の反映方法

`/etc/opbase-agent/agent.conf`を変更した場合は、サービスを再起動してください（設定項目は
[D05_REFERENCE.md](D05_REFERENCE.md)「設定ファイル（agent.conf）」参照）。

```bash
sudo systemctl restart opbase-agent
```

### opbase-agentの更新

導入済みのホストで新しい版の`agent/`ディレクトリを配置し、初回導入と同じ`sudo ./install.sh`を
再実行すると更新できます。変更が無ければ何もせず終了し、変更があれば自動的に再起動します。
更新が必要かどうか判断に迷う場合も、同様に再実行して問題ありません。

以下の場合は安全のため何も変更せず終了するので、表示された案内に従ってください:

- 新規インスタンス作成処理の実行中（完了後にあらためて実行してください）
- プラグインの反映の実行中、または反映前のバックアップが残っている（後述「プラグインの反映で
  残ったバックアップ」参照）
- グローバルRDCクローンに未コミットの変更がある（対処後にあらためて実行してください）
- グローバルRDCクローンが動作確認済みバージョンより新しい（対応する新しい版の`opbase-agent`へ
  アップグレードしてください）
- 更新が途中で失敗した（表示された理由に対処後、あらためて実行してください）

### 認証コンポーネント（opbase-auth）の運用

opbase本体と同じホストへ`--with-auth`で導入した認証コンポーネントの運用です
（[D02_AGENT-SETUP.md](D02_AGENT-SETUP.md)「インストール手順」参照）。

**ログインを許可するアカウントの追加・削除**: 許可グループ（既定: `opbase-admin`）への
追加・削除で行います。サービスの再起動は不要です。

```bash
sudo usermod -aG opbase-admin <ユーザー名>   # 追加
sudo gpasswd -d <ユーザー名> opbase-admin    # 削除
```

ログイン済みのセッションは、グループから削除しても有効期限まで継続します。

**許可グループの変更**: `/etc/opbase-agent/auth.conf`の`OPBASE_AUTH_ALLOWED_GROUP`を変更し、
サービスを再起動してください。指定したグループが存在しない間は、全員のログインが拒否されます。

```bash
sudo systemctl restart opbase-auth
```

**ログインの許可・拒否の確認**: `journalctl -u opbase-auth`に、ユーザー名と結果が記録されます
（パスワードは記録しません）。ログイン画面では拒否の理由を区別して表示しないため、理由は
ここで確認してください。

| 記録 | 意味 |
|---|---|
| `auth allowed: user=<ユーザー名>` | ログインを許可した |
| `auth denied: ... reason=pam_failed` | パスワードの誤り、アカウントのロック・有効期限切れ等（`pam=`にPAMの詳細） |
| `auth denied: ... reason=not_in_group` | 許可グループに所属していない |
| `auth denied: ... reason=group_missing` | 許可グループ自体が存在しない（`allowed group "<グループ名>" does not exist`の警告も記録） |
| `auth denied: ... reason=invalid_input` | ユーザー名・パスワードの形式が不正 |

**停止中の動き**: `opbase-auth`が停止している間は新たにログインできません（ログイン画面に
「認証先に到達できません」と表示されます）。ログイン済みのセッションは継続します。opbase本体は
30秒ごとに認証コンポーネントへの接続を確認しており、接続できなくなった時と復旧した時に、
イベント表示パネルへ監視異常として記録します（理由と対処は[D05_REFERENCE.md](D05_REFERENCE.md)
「認証コンポーネントの監視異常」参照）。

**更新**: `opbase-agent`と同様に`sudo ./install.sh`を再実行すると更新され、変更があれば
`opbase-auth`も再起動されます（前述「opbase-agentの更新」参照）。

### プラグインの反映で残ったバックアップ

プラグインの反映では、反映の前にDBのデータとプラグイン構成を`OPBASE_AGENT_BACKUP_DIR`
（既定: `/var/lib/opbase-agent/backup`）へバックアップし、反映の終了時に破棄します。次の場合は
バックアップが破棄されずに残ります。

- 反映の途中で`opbase-agent`が停止した（ホストの再起動等）
- 失敗・中止後の、反映前の状態への復元自体に失敗した（画面に「手作業での確認が必要」と表示されます）
- 失敗・中止後に、反映のために起動したコンテナ（migrate等を実行する一時コンテナ、バックアップ用の
  補助コンテナ）を削除できなかった（同じく「手作業での確認が必要」と表示されます）

`opbase-agent`は起動時に、残っているバックアップの対象ワークスペースで、反映のために起動した
コンテナが残っていれば削除します（停止前に動いていたmigrate等を止めるため）。削除した場合は
`journalctl -u opbase-agent`に`residual plugin reflect backup found; removed N container(s)`の
WARNINGが出ます。バックアップ自体は残るので、次の反映の開始時に扱いを選んでください。

バックアップが残っている間は、`opbase-agent`の更新（`install.sh`の再実行）は何も変更せずに終了
します。次にプラグインの反映を開始すると、残っているバックアップの対象インスタンスと作成日時が
表示され、「バックアップを削除して続行」または「今回は反映しない」を選べます。

復元に失敗した場合は、対象インスタンスの状態（コンテナ・プラグイン・DB）を確認してください。
保管先には次のファイルがあります。

| ファイル | 内容 |
|---|---|
| `metadata.json` | 対象（ワークスペース・ホスト・表示名）・作成日時・状態・退避したRedmineイメージ |
| `db_data.tar` | DBボリュームの中身 |
| `workspace_files.tar` | ワークスペースの`plugins/`・`.rdc_plugins/`・`.rdc_state`・`Gemfile.lock` |

退避したRedmineイメージには`<イメージ名>:opbase-backup`のタグが付いています。確認・対処が
済んだら、GUIの「バックアップを削除して続行」で削除するか、保管先の中身と退避用のタグ
（`docker image rm <イメージ名>:opbase-backup`）を手作業で削除してください。

### プラグインの反映の異常時の動きと確認方法

反映の実行中に、opbase本体・`opbase-agent`の停止や再起動、両者の間の通信の途絶が起きても、
反映のための排他と対象ホストでの処理は、次のとおりいずれ解放されます。

| 起きたこと | opbase本体 | `opbase-agent` |
|---|---|---|
| opbase本体の停止・再起動、通信の途絶 | 最後に`opbase-agent`と通信できてから10分後に反映の追跡を終了し、排他を解放する（opbase本体の再起動では、その時点で追跡が消える） | opbase本体から最後に状態を問い合わせられてから10分後に反映を中止し、反映前の状態に戻す |
| `opbase-agent`の停止・再起動 | 再接続後（または10分後）に反映の追跡を終了し、排他を解放する | 実行中の処理は止まる。反映のために起動したコンテナは、起動時に削除する。バックアップは残る（前節） |

反映前の状態への復元の処理自体が止まったまま進まない場合は、`sudo systemctl restart opbase-agent`
で止めてください。バックアップは残り、次の反映の開始時に表示されます。

後から何が起きたかを確認するには、次のログを参照してください。

| ログ | 場所 | 分かること |
|---|---|---|
| `opbase-agent`のログ | 対象ホストで`journalctl -u opbase-agent` | 反映の開始・各ステップの開始と終了（結果・終了コード・所要秒数）・終了、10分間の途絶による中止（WARNING）、起動時のコンテナの削除（WARNING） |
| 失敗の記録 | 対象ホストの`<ワークスペース>/opbase-failure.log` | 反映が失敗・中止したときの、失敗したコマンドの出力の末尾・中止の理由 |
| RDCのログ | 対象ホストの`<ワークスペース>/redmine-docker-workspace.log` | RDCの各コマンド（add-plugin・remove-plugin・migrate・check等）の詳しい出力 |
| opbase本体のログ | opbase本体のホストで`docker logs redmine-opbase-app-1` | 反映の受付・終了、追跡の終了とその理由（WARNING） |
| 残っているバックアップ | 対象ホストで`sudo ls -la /var/lib/opbase-agent/backup`（`OPBASE_AGENT_BACKUP_DIR`） | バックアップが残っているか（前節） |

`journalctl`・`docker logs`のログは、それぞれjournaldとDockerの保持設定に従って古いものから
削除されます。

## イベント監視の調整

### 除外パターンのカスタマイズ

`opbase-event-ignore-patterns.yml`は、運用イベント監視機能がシステムログ・Redmineログの異常を
検知する際に「無視してよいノイズ」を除外するための設定ファイルです。自由に編集・追記できます。
backendは5分ごとにファイルの変更を検知し、再起動なしで反映します。

システムログ・Redmineログの異常検知自体は、環境によらず一般的にノイズと判断できるパターンを
あらかじめ除外したうえで検知します。このファイルでは、環境固有の追加パターンを除外できます。

### Redmineログのローテートについて

`opbase-agent`は、Redmineログ異常検知のため各インスタンスの`production.log`を継続的に読み取り
ます。ホスト側で独自にログローテートを設定する場合は、`production.log.1`のような**番号サフィックス
方式**（`logrotate`の既定的な命名）を使用してください。それ以外の方式（日付サフィックス、
ローテート時点での即時圧縮等）を使うと、ローテートの前後でログの一部を取りこぼす可能性があります
（取りこぼした場合は監視エラーイベントとして記録されますが、データ自体は復旧できません）。

## 公開設定の運用

Apacheのリバースプロキシによる公開設定（基本構成）のセットアップは
[D01_SETUP.md](D01_SETUP.md)「Apacheの設定」を参照してください。ここでは、導入後に
発生する公開設定の運用操作を説明します。

### 既存の手作業設定の移行

opbaseの導入前から手作業で公開設定を行っているインスタンスは、opbaseの管理下には
取り込みません。以下の手順で、公開設定の置き場所とファイル名だけを、opbaseが使う形
（書き込み先ディレクトリ内の`<relative-url-rootの末尾>.conf`）に揃えます。

- 移行したファイルの先頭には、opbaseの管理マーカー（`# Managed by opbase. Do not edit manually.`）
  を**付けないでください**。マーカーの無いファイルは、opbaseによる上書き・削除の対象外になります
  （同じ名前で作成しようとした場合は事前チェックで止まり、仮に書き込みに進んでもエラーになって
  既存のファイルには触れません）。
- 転送先の書き方（末尾の`/`の有無等）は変えずに、そのまま移してください。移行で転送の挙動を
  変えないためです。

**(A) 基本構成の`<VirtualHost>`に直接記述している場合**

例として、`/etc/httpd/conf.d/reverse.conf`の`<VirtualHost>`に次の記述がある場合:

```apache
ProxyPass        /redmine7 http://127.0.0.1:38080/redmine7/
ProxyPassReverse /redmine7 http://127.0.0.1:38080/redmine7/
```

1. 基本構成のファイルをバックアップします。

   ```bash
   sudo cp -p /etc/httpd/conf.d/reverse.conf /etc/httpd/conf.d/reverse.conf.bak-$(date +%Y%m%d%H%M%S)
   ```

2. インスタンスごとに、`ProxyPass`/`ProxyPassReverse`の組を書き込み先ディレクトリの
   `<末尾>.conf`へ切り出します。

   ```apache
   # /etc/httpd/conf.d/opbase.d/redmine7.conf
   # 手作業で管理する公開設定（opbaseの管理外）
   ProxyPass        /redmine7 http://127.0.0.1:38080/redmine7/
   ProxyPassReverse /redmine7 http://127.0.0.1:38080/redmine7/
   ```

3. 基本構成のファイルから、切り出した行を削除します。
4. `sudo apachectl configtest`で構文を確認します。失敗した場合は、バックアップから基本構成を
   戻し、切り出したファイルを削除してください。
5. `sudo systemctl reload httpd`で反映し、各公開パスへ移行前と同じように到達できることを
   確認します（例: 移行前後で`curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' http://localhost/redmine7`
   の結果が一致すること）。

移行は1インスタンスずつ（手順2〜5を繰り返す）行うことを推奨します。問題が起きた場合に原因の
切り分けと切り戻しが容易になります。件数が多い場合は、まとめて切り出してから手順4・5を1回で
行ってもかまいません。

**(B) インスタンスごとの設定ファイルに分かれている場合**

1. 設定ファイルを、内容は変えずに書き込み先ディレクトリへ`<末尾>.conf`の名前で移します
   （先頭が管理マーカーでないことを確認してください）。
2. 元の場所を読み込んでいた`Include`等の記述があれば削除します（同じ設定を二重に読み込まない
   ため）。
3. 以降は(A)の手順4・5と同じです。

### 公開設定を手作業で削除する場合

作成に成功したインスタンスを`scripts/delete-workspace.sh`等で削除した場合、公開設定ファイルは
残ります。書き込み先ディレクトリから該当の`<末尾>.conf`を削除し、`sudo apachectl configtest`の
後に`sudo systemctl reload httpd`で反映してください。

（GUIの新規作成フローで「破棄して終了」を選んだ場合は、公開設定も自動的に削除されます。
[D04_GUI_MANUAL.md](D04_GUI_MANUAL.md)「作成失敗の場合」参照）
