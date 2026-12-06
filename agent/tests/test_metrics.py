"""metrics (opbase_agent.metrics) の単体テスト

opbase-agentが標準ライブラリのみでホストのCPU使用率・メモリ使用量・ディスク使用量を算出する
（13-DESIGN-host-selection-and-metrics.md「2. 方式設計」参照）。node_exporterと同じ生データ
（`/proc/stat`・`/proc/meminfo`・`/proc/mounts`）を読み、同じ計算対象に限定する
（node_exporterの全メトリクスは再実装しない）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    EXCLUDED_FSTYPES: frozenset[str]  # {"tmpfs", "overlay", "squashfs", "devtmpfs"}（OPB-REQ-F0501）

    def parse_cpu_seconds(
        stat_content: str, clk_tck: float = 100.0, cpu_count: int = 1
    ) -> dict[str, float]
        # `/proc/stat`の内容(文字列)から、先頭の"cpu "行(全コア合算)を解析し、
        # {"idle": ..., "user": ..., "system": ..., "iowait": ...}を秒単位(jiffies/clk_tck)で
        # 返す。さらにcpu_countで割り、コアごとの平均値へ正規化する（2026-08-23実機確認で
        # 判明・design_log参照。既存F0501のPromQL `avg(rate(...[5m]))*100` は、
        # node_exporterがコアごとの値を公開し`avg()`で0〜1へ正規化する前提のため、
        # 全コア合算値のままだとコア数倍された値になり範囲を大きく外れる）

    def parse_memory_bytes(meminfo_content: str) -> tuple[int, int]
        # `/proc/meminfo`の内容から (mem_total_bytes, mem_available_bytes) を返す
        # (MemTotal/MemAvailable行、kB表記をバイトへ変換: 値 * 1024)

    def parse_filesystem_mountpoints(mounts_content: str) -> list[dict]
        # `/proc/mounts`の内容から、EXCLUDED_FSTYPESに該当しないエントリのみを
        # [{"mountpoint": "...", "fstype": "..."}, ...] の形で返す（OPB-REQ-F0501の
        # 疑似ファイルシステム除外条件と一致させる）

    def collect_filesystem_usage(mountpoint: str) -> dict
        # os.statvfs(mountpoint)を呼び、{"mountpoint": mountpoint,
        # "size_bytes": f_frsize*f_blocks, "avail_bytes": f_frsize*f_bavail} を返す

    def collect(
        stat_path: str = "/proc/stat",
        meminfo_path: str = "/proc/meminfo",
        mounts_path: str = "/proc/mounts",
        clk_tck: float = 100.0,
        cpu_count: int | None = None,  # Noneの場合os.cpu_count()（実コア数）を使う
    ) -> dict
        # {"cpu_seconds": {...}, "mem_total_bytes": ..., "mem_available_bytes": ...,
        #  "filesystems": [{"mountpoint":..., "fstype":..., "size_bytes":..., "avail_bytes":...}, ...]}
        # を返す。host_metrics_request応答（client.py経由でopbaseへ返す"data"フィールド）と
        # 同じ形状とする。

対応要件: OPB-REQ-F0509
"""
from __future__ import annotations

import os

import pytest

from opbase_agent import metrics

SAMPLE_STAT = """\
cpu  132890 5901 62047 4519812 4234 0 4344 0 0 0
cpu0 66445 2950 31023 2259906 2117 0 2172 0 0 0
intr 12345 0 0 0
"""

SAMPLE_MEMINFO = """\
MemTotal:       16000000 kB
MemFree:         2000000 kB
MemAvailable:    8000000 kB
Buffers:          100000 kB
"""

SAMPLE_MOUNTS = """\
/dev/sda1 / ext4 rw,relatime 0 0
tmpfs /run tmpfs rw,nosuid,size=100000k 0 0
overlay /var/lib/docker/overlay2/abc/merged overlay rw,relatime 0 0
/dev/sdb1 /data xfs rw,relatime 0 0
squashfs /snap/core/1234 squashfs ro 0 0
devtmpfs /dev devtmpfs rw,nosuid 0 0
proc /proc proc rw,nosuid 0 0
sysfs /sys sysfs rw,nosuid 0 0
drvfs /mnt/c 9p rw,noatime 0 0
"""


def test_parse_cpu_seconds_converts_jiffies_to_seconds() -> None:
    """先頭のcpu行(全コア合算)をclk_tckで割って秒へ変換する（cpu_count既定値1、正規化なし）"""
    result = metrics.parse_cpu_seconds(SAMPLE_STAT, clk_tck=100.0)

    assert result["user"] == pytest.approx(1328.90)
    assert result["system"] == pytest.approx(620.47)
    assert result["idle"] == pytest.approx(45198.12)
    assert result["iowait"] == pytest.approx(42.34)


def test_parse_cpu_seconds_normalizes_by_cpu_count() -> None:
    """回帰テスト（2026-08-23実機確認）: cpu_countで割り、コアごとの平均値へ正規化する。
    正規化しないと、既存F0501のPromQL（avg(rate(...[5m]))*100が0〜1想定）にコア数倍の
    値を渡すことになり、CPU使用率が0〜100%の範囲を大きく外れて表示されなくなる"""
    result = metrics.parse_cpu_seconds(SAMPLE_STAT, clk_tck=100.0, cpu_count=4)

    assert result["idle"] == pytest.approx(45198.12 / 4)


def test_parse_memory_bytes_converts_kb_to_bytes() -> None:
    """MemTotal/MemAvailableをkB表記からバイトへ変換する"""
    total, available = metrics.parse_memory_bytes(SAMPLE_MEMINFO)

    assert total == 16000000 * 1024
    assert available == 8000000 * 1024


def test_parse_filesystem_mountpoints_excludes_pseudo_filesystems() -> None:
    """OPB-REQ-F0501: tmpfs/overlay/squashfs/devtmpfs/proc/sysfs/9p等の疑似ファイルシステムを
    除外し、実ファイルシステムのみ残す（2026-08-23、WSL2実機確認でproc/sysfs/9p等の
    追加除外が必要と判明。EXCLUDED_FSTYPES参照）"""
    result = metrics.parse_filesystem_mountpoints(SAMPLE_MOUNTS)

    mountpoints = {entry["mountpoint"] for entry in result}
    assert mountpoints == {"/", "/data"}
    fstypes = {entry["fstype"] for entry in result}
    assert fstypes == {"ext4", "xfs"}


def test_collect_filesystem_usage_uses_statvfs(monkeypatch: pytest.MonkeyPatch) -> None:
    """os.statvfsの結果(f_frsize*f_blocks/f_bavail)からsize_bytes/avail_bytesを算出する"""

    class FakeStatvfs:
        f_frsize = 4096
        f_blocks = 1000
        f_bavail = 600

    monkeypatch.setattr(os, "statvfs", lambda path: FakeStatvfs())

    result = metrics.collect_filesystem_usage("/")

    assert result["mountpoint"] == "/"
    assert result["size_bytes"] == 4096 * 1000
    assert result["avail_bytes"] == 4096 * 600


def test_collect_composes_cpu_memory_and_filesystems(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPB-REQ-F0509: collect()がCPU/メモリ/ディスクの3指標をまとめて返す
    （host_metrics_request応答のdataフィールドと同じ形状）"""
    stat_path = tmp_path / "stat"
    stat_path.write_text(SAMPLE_STAT)
    meminfo_path = tmp_path / "meminfo"
    meminfo_path.write_text(SAMPLE_MEMINFO)
    mounts_path = tmp_path / "mounts"
    mounts_path.write_text(SAMPLE_MOUNTS)

    class FakeStatvfs:
        f_frsize = 4096
        f_blocks = 1000
        f_bavail = 600

    monkeypatch.setattr(os, "statvfs", lambda path: FakeStatvfs())

    result = metrics.collect(
        stat_path=str(stat_path),
        meminfo_path=str(meminfo_path),
        mounts_path=str(mounts_path),
        cpu_count=1,
    )

    assert result["mem_total_bytes"] == 16000000 * 1024
    assert result["mem_available_bytes"] == 8000000 * 1024
    assert result["cpu_seconds"]["idle"] == pytest.approx(45198.12)
    filesystem_mountpoints = {fs["mountpoint"] for fs in result["filesystems"]}
    assert filesystem_mountpoints == {"/", "/data"}
    assert all(fs["size_bytes"] == 4096 * 1000 for fs in result["filesystems"])


def test_collect_defaults_cpu_count_to_os_cpu_count(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cpu_count未指定の場合、os.cpu_count()（実コア数）で正規化する"""
    stat_path = tmp_path / "stat"
    stat_path.write_text(SAMPLE_STAT)
    meminfo_path = tmp_path / "meminfo"
    meminfo_path.write_text(SAMPLE_MEMINFO)
    mounts_path = tmp_path / "mounts"
    mounts_path.write_text(SAMPLE_MOUNTS)

    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "statvfs", lambda path: type("S", (), {"f_frsize": 4096, "f_blocks": 1000, "f_bavail": 600})())

    result = metrics.collect(
        stat_path=str(stat_path), meminfo_path=str(meminfo_path), mounts_path=str(mounts_path)
    )

    assert result["cpu_seconds"]["idle"] == pytest.approx(45198.12 / 4)
