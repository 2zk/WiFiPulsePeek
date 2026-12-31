"""受信したフレームの解析（OS に依存しない）。

入口は decode_frame。壊れたフレームでも例外は送出せず、解析できた範囲を DecodedFrame で返す。
"""

from wpp.decode.frame import DecodedFrame, FcsStatus, decode_frame

__all__ = ["DecodedFrame", "FcsStatus", "decode_frame"]
