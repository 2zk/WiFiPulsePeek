"""観測 NIC の安全な取り扱い（Linux 専用）。

管理経路を守るため、次の例外は呼び出し側で分けて扱う。

- 停止すべきもの（再試行しない）: RouteChangedError、MonitorCleanupError、RegulatoryDomainError、
  MonitorInterrupted
- バックオフして再試行するもの: DeviceDiscoveryError、MonitorError（作成の失敗）、RouteSnapshotError、
  ChannelError

どの例外のメッセージにも、IP アドレス、MAC アドレス、コマンドの出力は含めない。
"""
