"""モニタ IF からの受信（AF_PACKET、Linux 専用）。受信専用で、送信はしない。

テストでは PacketSource と同じ形の偽物に差し替える。
"""

import socket
import struct
from typing import Protocol


class PacketSource(Protocol):
    def receive(self, timeout: float) -> tuple[bytes, int | None] | None:
        """(フレーム, カーネルの受信時刻 ns（UTC）) を返す。時間切れなら None。"""
        ...

    def drops(self) -> int:
        """前回の呼び出しから取りこぼしたフレーム数。"""
        ...

    def close(self) -> None: ...


_ETH_P_ALL = 0x0003
_SOL_PACKET = getattr(socket, "SOL_PACKET", 263)
_PACKET_STATISTICS = 6
_SO_TIMESTAMPNS = getattr(socket, "SO_TIMESTAMPNS", 35)
_SO_RCVBUFFORCE = getattr(socket, "SO_RCVBUFFORCE", 33)
_TIMESPEC = struct.Struct("@qq")
_PACKET_STATS = struct.Struct("@II")


class PacketSocket:
    """モニタ IF から radiotap 付きのフレームを受け取る。受信専用で、送信はしない。"""

    def __init__(self, interface: str, *, buffer_bytes: int = 8 * 1024 * 1024) -> None:
        family = getattr(socket, "AF_PACKET", None)
        if family is None:
            raise OSError("AF_PACKET は Linux でだけ使える")
        self._socket = socket.socket(family, socket.SOCK_RAW, socket.htons(_ETH_P_ALL))
        try:
            try:
                self._socket.setsockopt(socket.SOL_SOCKET, _SO_RCVBUFFORCE, buffer_bytes)
            except OSError:
                self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer_bytes)
            self._socket.setsockopt(socket.SOL_SOCKET, _SO_TIMESTAMPNS, 1)
            self._socket.bind((interface, 0))
        except OSError:
            self._socket.close()
            raise
        self._ancillary_size = socket.CMSG_SPACE(_TIMESPEC.size)

    def receive(self, timeout: float) -> tuple[bytes, int | None] | None:
        self._socket.settimeout(max(timeout, 0.0001))
        try:
            data, ancillary, _flags, _address = self._socket.recvmsg(65536, self._ancillary_size)
        except TimeoutError:
            return None
        stamp = None
        for level, kind, payload in ancillary:
            if level == socket.SOL_SOCKET and kind == _SO_TIMESTAMPNS and len(payload) >= _TIMESPEC.size:
                seconds, nanoseconds = _TIMESPEC.unpack_from(payload)
                stamp = seconds * 1_000_000_000 + nanoseconds
        return data, stamp

    def drops(self) -> int:
        # 読み出すとカーネル側の値は 0 に戻る
        return _PACKET_STATS.unpack(self._socket.getsockopt(_SOL_PACKET, _PACKET_STATISTICS, _PACKET_STATS.size))[1]

    def close(self) -> None:
        self._socket.close()
