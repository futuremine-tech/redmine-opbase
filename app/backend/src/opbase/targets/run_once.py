"""`python -m opbase.targets.run_once` として entrypoint.sh から呼ばれる、
opbase-targets.d/ の起動時検証スクリプト（`opbase.provision.run_once` と同じ「uvicorn起動前に
一度だけ同期実行し、失敗時は非ゼロ終了でコンテナ起動を失敗させる」パターンを踏襲する）。

必須項目（表示名・ホスト識別子・所在区分・ワークスペースパス）の欠落、認証委譲フラグ
primaryの0件/複数件、fallbackの複数件は、理由を明示してapp起動そのものを失敗させる
（OPB-REQ-F0001, F0004, F0005）。

URL・稼働イメージ名・バージョンタグの自動取得（enrichment）はここでは行わない。
`/ws/agent` はuvicorn起動後に初めて待ち受けを開始するため、この時点ではまだどの
opbase-agentも接続し得ない。app起動後は `opbase.main.create_inner_app` がlifespanで
起動する `StateCacheService.run_forever` が、最初のサイクルから即座にenrichmentを試み、
以後は無期限にリトライする。起動時点でURLが未確定のエントリがあっても、そのことを理由に
app自体の起動を失敗させることはない（OPB-REQ-F0005後段の訂正、11-DESIGN-registry-and-
opbase-agent.md 1節参照）。

構造検証に成功した場合、続けてblackbox_exporter用のプローブ対象ファイル（Prometheus
file_sd形式）を生成する（OPB-REQ-F0507）。書き出し先は`app`・`prometheus`双方にbind mount
された共有ディレクトリ。構造検証が失敗した場合はこの生成を行わない
（12-DESIGN-instance-list-display-and-service-state.md 7節参照）。

対応要件: OPB-REQ-F0001, OPB-REQ-F0002, OPB-REQ-F0004, OPB-REQ-F0005, OPB-REQ-F0507
"""
from __future__ import annotations

import sys
from pathlib import Path

from opbase.main import DEFAULT_TARGETS_DIR
from opbase.targets.blackbox_targets import write_file_sd
from opbase.targets.registry import RegistryValidationError, load_all, validate

DEFAULT_BLACKBOX_TARGETS_PATH = Path("/prometheus-blackbox-targets/opbase-targets.json")


def main() -> None:
    try:
        entries = load_all(Path(DEFAULT_TARGETS_DIR))
        validate(entries)
    except RegistryValidationError as exc:
        print(f"opbase-targets.d validation failed: {exc}", file=sys.stderr)
        sys.exit(1)

    write_file_sd(entries, DEFAULT_BLACKBOX_TARGETS_PATH)


if __name__ == "__main__":
    main()
