# 変更履歴

## v0.1.2 (2026-12-14)

- プラグインの追加・削除・更新をopbase-agent経由でリモートのRedmineコンテナへ反映できるプラグイン管理機能を追加した
- 反映中はagent側で新規作成・同じワークスペースの起動停止を拒否するようにし、agentとの通信断が続いた場合は反映ジョブを失敗させ排他を解放するようにした
- インスタンスの稼働中の判断をRedmineのコンテナの状態で統一し、反映の進捗・中断表示をGUIに追加した
- `opbase.cnf`と`agent.conf`の間で一致させる必要がある設定値（共有シークレット・`OPBASE_URL`等）を自動的にやり取りして反映する、エージェント登録ネゴシエーションツール（`tools/register.py`・`agent/install.sh --register`）を追加した

## v0.1.1 (2026-12-08)

- opbase-agentのインストーラ（`agent/install.sh`）が使うPythonの自動探索を、固定の候補リストではなく、
  PATH上の`python3.N`系の実行ファイルを列挙して3.11以上のものを選ぶ方式に変更した
- opbase-agentの導入手順（`docs/D02_AGENT-SETUP.md`）に、`sudo PYTHON=...`でのPythonの指定方法と、
  プロキシ環境向けのsudoersの`env_keep`設定手順を追記した

## v0.1.0 (2026-12-07)

- 初回リリース
