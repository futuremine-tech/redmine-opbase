# 変更履歴

## v0.1.1 (2026-12-08)

- opbase-agentのインストーラ（`agent/install.sh`）が使うPythonの自動探索を、固定の候補リストではなく、
  PATH上の`python3.N`系の実行ファイルを列挙して3.11以上のものを選ぶ方式に変更した
- opbase-agentの導入手順（`docs/D02_AGENT-SETUP.md`）に、`sudo PYTHON=...`でのPythonの指定方法と、
  プロキシ環境向けのsudoersの`env_keep`設定手順を追記した

## v0.1.0 (2026-12-07)

- 初回リリース
