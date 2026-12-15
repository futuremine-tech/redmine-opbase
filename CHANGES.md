# 変更履歴

## v0.2.0 (2026-12-15)

- ログインをRedmineによる認証代行から、LinuxアカウントのPAM認証へ変更
- プラグイン管理機能を追加（プラグインの追加・削除・更新）
- エージェント登録ネゴシエーションツール（`tools/register.py`）を追加
- ホストのプロキシ環境変数と、独自CA証明書に対応
- 組み込みのredmine-docker-workspace-toolのバージョンをv0.9.8dへ更新

## v0.1.1 (2026-12-08)

- opbase-agentのインストーラ（`agent/install.sh`）が使うPythonの自動探索を、固定の候補リストではなく、
  PATH上の`python3.N`系の実行ファイルを列挙して3.11以上のものを選ぶ方式に変更した
- opbase-agentの導入手順（`docs/D02_AGENT-SETUP.md`）に、`sudo PYTHON=...`でのPythonの指定方法と、
  プロキシ環境向けのsudoersの`env_keep`設定手順を追記した

## v0.1.0 (2026-12-07)

- 初回リリース
