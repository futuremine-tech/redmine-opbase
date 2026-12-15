# redmine-opbase

Redmine運用基盤（opbase）の実装リポジトリです。

## 概要

opbaseは、Redmineの運用・保守を統合的に行うための基盤を目指すアプリケーションです。以下の
機能を、単一のログインでまとめて提供します。

- Redmineサーバが稼働するホストの基本メトリクス（CPU使用率・メモリ使用量・ディスク使用量）を
  可視化するダッシュボード
- 登録した各Redmineインスタンスの稼働状況（バージョン・コンテナ稼働・応答確認等）の一覧表示
- システムログ・Redmineログの異常、リソースしきい値超過等を検知する運用イベント監視
- 新規Redmineインスタンスの作成（外部公開のためのApache設定の自動化を含む）
- 登録済みインスタンスへのプラグインの追加・更新・削除（予約してまとめて反映。反映前に
  DB・プラグイン構成をバックアップし、失敗・中止時は反映前の状態へ自動的に戻す）

Grafana・Prometheusの存在を意識する必要はなく、opbaseのログイン画面からそのままダッシュボードへ
到達できます。ログインには、opbaseを動かすホストのLinuxアカウント（PAM認証）を使うため、
opbase独自のアカウント管理は行いません。Redmineの二要素認証の設定にかかわらず利用でき、
Redmineインスタンスが1件も無い状態でもログインできます。

## 対象ユーザー

- Redmineサーバの運用を担当するシステム管理者

## 動作環境・前提条件

- Docker および `docker compose` プラグインが利用可能なLinuxホスト
- opbaseを動かすホストに、ログインに使う認証コンポーネント（`opbase-agent`に同梱）を
  `install.sh --with-auth`で導入し、ログインに使うLinuxアカウントを許可グループ（既定:
  `opbase-admin`）に追加すること
- `opbase-agent`導入ホストにはgit・Python 3.11以上が必要

詳細は[docs/D01_SETUP.md](docs/D01_SETUP.md)・[docs/D02_AGENT-SETUP.md](docs/D02_AGENT-SETUP.md)
を参照してください。

## ドキュメント

- [docs/D01_SETUP.md](docs/D01_SETUP.md) — opbase本体のセットアップ
- [docs/D02_AGENT-SETUP.md](docs/D02_AGENT-SETUP.md) — opbase-agentおよび認証コンポーネントのセットアップ
- [docs/D03_OPERATIONS.md](docs/D03_OPERATIONS.md) — 導入後の運用・保守
- [docs/D04_GUI_MANUAL.md](docs/D04_GUI_MANUAL.md) — GUI操作マニュアル
- [docs/D05_REFERENCE.md](docs/D05_REFERENCE.md) — 設定ファイル・イメージカタログのリファレンス

## 用語集

| 用語 | 説明 |
|---|---|
| opbase | 本リポジトリで実装するアプリケーション本体（Web UI・バックエンド） |
| opbase-agent | 監視対象のRedmineインスタンスが稼働する各ホストへ導入するエージェント。稼働状況の取得や、新規インスタンス作成機能を担う |
| 認証コンポーネント（opbase-auth） | `opbase-agent`に同梱し、opbaseを動かすホストへ導入する常駐プログラム。opbaseへのログインを、ホストのLinuxアカウント（PAM）と許可グループで判定する |
| [redmine-docker-workspace-tool](https://github.com/futuremine-tech/redmine-docker-workspace-tool)（通称RDC） | Docker上でRedmineインスタンスを構築・管理するツール。`opbase-agent`が新規インスタンス作成時に内部で使用する |

## ライセンス

Copyright (C) 2026 Futuremine Technologies

GNU General Public License v2 or later (GPL-2.0-or-later) の下で配布されます。詳細は
[LICENSE](LICENSE) を参照してください。
