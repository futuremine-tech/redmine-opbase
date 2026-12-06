"""ホストのCPU使用率・メモリ使用量・ディスク使用量の自己計測
(13-DESIGN-host-selection-and-metrics.md「2. 方式設計」参照)

`/proc/stat`・`/proc/meminfo`・`/proc/mounts`・`os.statvfs`のみを用い、標準ライブラリ以外に
依存しない。node_exporterが読んでいるのと同じ生データを使うことで、既存F0501のPromQL
（`rate(node_cpu_seconds_total[5m])`等）と互換なメトリクス名・意味論を維持する。

対象範囲はF0501の3パネル分（CPU使用率・メモリ使用量・ディスク使用量）に限定し、
node_exporterの全メトリクスは再実装しない。

対応要件: OPB-REQ-F0509
"""
from __future__ import annotations

import os

# OPB-REQ-F0501の疑似ファイルシステム除外条件（「tmpfs・overlay・squashfs・devtmpfs等」の
# 「等」）を、node_exporterの既定除外リストに準じて具体化したもの。実機（WSL2）での動作確認で、
# 4種類のみでは`proc`・`sysfs`・`cgroup2`・`devpts`・`mqueue`・`nsfs`・`debugfs`・`configfs`・
# `binfmt_misc`・`rootfs`等の疑似ファイルシステムが除外されず、ディスク使用量パネルに大量の
# マウントポイントが表示される問題が判明したため拡張した（2026-08-23、design_log参照）。
# `9p`はWSL2のWindows側ドライブ透過マウント（`/mnt/c`等）で、通常のLinuxサーバでは使われない
# ため一律除外に加えても本番環境への影響はない。
EXCLUDED_FSTYPES = frozenset({
    "9p",
    "autofs",
    "binfmt_misc",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "efivarfs",
    "fusectl",
    "hugetlbfs",
    "iso9660",
    "mqueue",
    "nsfs",
    "overlay",
    "proc",
    "procfs",
    "pstore",
    "rootfs",
    "rpc_pipefs",
    "securityfs",
    "selinuxfs",
    "squashfs",
    "sysfs",
    "tmpfs",
    "tracefs",
})

_CPU_FIELD_NAMES = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")


def parse_cpu_seconds(
    stat_content: str, clk_tck: float = 100.0, cpu_count: int = 1
) -> dict[str, float]:
    """`/proc/stat`の先頭"cpu "行(全コア合算)を秒単位(jiffies/clk_tck)へ変換して返す。

    既存F0501のPromQL（`avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100`）は、
    node_exporterが`cpu`ラベル付きのコアごとの値を公開し、`avg()`でコア間平均を取ることで
    0〜1の割合へ正規化する前提で書かれている。本関数は`/proc/stat`の先頭行（全コア合算）
    しか扱わないため、`cpu_count`で割ることでコアごとの平均値へあらかじめ正規化し、
    既存PromQLをそのまま使えるようにする（正規化しないと、コア数倍された値になり
    `avg()`が意味を持たず、0〜100%の範囲を大きく外れる値になる。2026-08-23実機確認で
    判明、design_log参照）。"""
    for line in stat_content.splitlines():
        if line.startswith("cpu "):
            fields = line.split()[1:]
            values = {
                name: int(value) / clk_tck / cpu_count
                for name, value in zip(_CPU_FIELD_NAMES, fields)
            }
            return {
                "idle": values["idle"],
                "user": values["user"],
                "system": values["system"],
                "iowait": values["iowait"],
            }
    raise ValueError("cpu line not found in /proc/stat content")


def parse_memory_bytes(meminfo_content: str) -> tuple[int, int]:
    """`/proc/meminfo`のMemTotal/MemAvailable(kB表記)をバイトへ変換して返す
    (mem_total_bytes, mem_available_bytes)"""
    values: dict[str, int] = {}
    for line in meminfo_content.splitlines():
        for key in ("MemTotal", "MemAvailable"):
            if line.startswith(f"{key}:"):
                # 例: "MemTotal:       16000000 kB"
                values[key] = int(line.split()[1]) * 1024
    return values["MemTotal"], values["MemAvailable"]


def parse_filesystem_mountpoints(mounts_content: str) -> list[dict]:
    """`/proc/mounts`から、EXCLUDED_FSTYPESに該当しないエントリのみを
    [{"mountpoint": ..., "fstype": ...}, ...] の形で返す(OPB-REQ-F0501)"""
    result: list[dict] = []
    for line in mounts_content.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        _device, mountpoint, fstype = fields[0], fields[1], fields[2]
        if fstype in EXCLUDED_FSTYPES:
            continue
        result.append({"mountpoint": mountpoint, "fstype": fstype})
    return result


def collect_filesystem_usage(mountpoint: str) -> dict:
    """os.statvfs(mountpoint)からsize_bytes/avail_bytesを算出する"""
    stat = os.statvfs(mountpoint)
    return {
        "mountpoint": mountpoint,
        "size_bytes": stat.f_frsize * stat.f_blocks,
        "avail_bytes": stat.f_frsize * stat.f_bavail,
    }


def collect(
    stat_path: str = "/proc/stat",
    meminfo_path: str = "/proc/meminfo",
    mounts_path: str = "/proc/mounts",
    clk_tck: float = 100.0,
    cpu_count: int | None = None,
) -> dict:
    """CPU使用率・メモリ使用量・ディスク使用量をまとめて返す
    (host_metrics_request応答のdataフィールドと同じ形状)"""
    if cpu_count is None:
        cpu_count = os.cpu_count() or 1
    with open(stat_path, encoding="utf-8") as f:
        cpu_seconds = parse_cpu_seconds(f.read(), clk_tck=clk_tck, cpu_count=cpu_count)
    with open(meminfo_path, encoding="utf-8") as f:
        mem_total_bytes, mem_available_bytes = parse_memory_bytes(f.read())
    with open(mounts_path, encoding="utf-8") as f:
        mount_entries = parse_filesystem_mountpoints(f.read())

    filesystems = []
    for entry in mount_entries:
        usage = collect_filesystem_usage(entry["mountpoint"])
        filesystems.append({**entry, **usage})

    return {
        "cpu_seconds": cpu_seconds,
        "mem_total_bytes": mem_total_bytes,
        "mem_available_bytes": mem_available_bytes,
        "filesystems": filesystems,
    }
