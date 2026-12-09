"""Wire framing.

One frame on the socket looks like:

    b"MWS1" | uint32 sealed_len | sealed

`sealed` is AES-GCM output whose plaintext is:

    uint32 header_len | header (JSON, utf-8) | body (raw bytes)

Keeping the body outside the JSON means images and files are not base64-inflated.
"""

from __future__ import annotations

import json
import socket
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from . import PROTOCOL_VERSION
from .crypto import open_sealed, seal

MAGIC = b"MWS1"
HEADER_STRUCT = struct.Struct(">4sI")
LEN_STRUCT = struct.Struct(">I")

# Message types
HELLO = "hello"
CLIP = "clip"
PING = "ping"
PONG = "pong"
BYE = "bye"
# Keyboard and mouse forwarding. Older peers hit the "unknown message type"
# branch and ignore these, so a mixed-version pair still syncs clipboards.
INPUT = "input"
# Workspace primary-device handoff (tells peers which device is now Primary).
PRIMARY = "primary"

# Chunked transfer message types
XFER_START = "xfer_start"
XFER_CHUNK = "xfer_chunk"
XFER_FINISH = "xfer_finish"
XFER_CANCEL = "xfer_cancel"

# Capability flags
CAP_CHUNKED_XFER = "chunked-xfer"

# Clipboard payload kinds
KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_FILES = "files"


class ProtocolError(Exception):
    pass


class PayloadTooLarge(ProtocolError):
    pass


@dataclass
class Message:
    type: str
    header: dict[str, Any] = field(default_factory=dict)
    body: bytes = b""

    def get(self, key: str, default: Any = None) -> Any:
        return self.header.get(key, default)


def encode(msg: Message, key: bytes) -> bytes:
    """Encode a message: stamp it with msg_id/timestamp if needed, then seal.
    
    Modifies msg.header in-place to add msg_id and msg_ts for state-changing messages.
    """
    stamp_message(msg)
    header = dict(msg.header)
    header["type"] = msg.type
    header["v"] = PROTOCOL_VERSION
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    plaintext = LEN_STRUCT.pack(len(header_bytes)) + header_bytes + msg.body
    sealed = seal(key, plaintext, aad=MAGIC)
    return HEADER_STRUCT.pack(MAGIC, len(sealed)) + sealed


def _is_state_changing_message(msg_type: str) -> bool:
    """Return True if this message type changes state and needs replay protection."""
    return msg_type in (CLIP, INPUT, PRIMARY, XFER_START, XFER_CHUNK, XFER_FINISH, XFER_CANCEL)


def stamp_message(msg: Message) -> None:
    """Add unique msg_id and timestamp to a message for replay protection.
    
    This is called on state-changing outbound messages before encoding.
    Modifies the message header in-place.
    """
    if _is_state_changing_message(msg.type):
        msg.header["msg_id"] = str(uuid.uuid4())
        msg.header["msg_ts"] = time.time()


def validate_message_metadata(msg: Message, allow_missing: bool = True) -> bool:
    """Validate msg_id and timestamp presence/type.
    
    For state-changing messages:
    - If allow_missing=False, both msg_id and msg_ts must be present.
    - If allow_missing=True, accept either presence (for legacy backward compat)
      or both present.
    
    Returns True if validation passed, False otherwise.
    """
    if not _is_state_changing_message(msg.type):
        return True  # Non-state-changing messages don't need metadata
    
    has_msg_id = "msg_id" in msg.header
    has_msg_ts = "msg_ts" in msg.header
    
    # Both present or both absent
    if has_msg_id == has_msg_ts:
        # If present, check types
        if has_msg_id:
            msg_id = msg.header.get("msg_id")
            msg_ts = msg.header.get("msg_ts")
            return isinstance(msg_id, str) and isinstance(msg_ts, (int, float))
        # Both absent: OK if legacy
        return allow_missing
    
    # One present, one missing: invalid
    return False


def _recv_exactly(sock: socket.socket, n: int) -> bytes:
    """Read exactly n bytes or raise. Sockets are free to return short reads."""
    chunks: list[bytes] = []
    remaining = n
    while remaining:
        chunk = sock.recv(min(remaining, 1 << 20))
        if not chunk:
            raise ConnectionError("peer closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_message(sock: socket.socket, key: bytes, max_bytes: int) -> Message:
    magic, sealed_len = HEADER_STRUCT.unpack(_recv_exactly(sock, HEADER_STRUCT.size))
    if magic != MAGIC:
        raise ProtocolError(f"bad magic {magic!r} - not a MacWinShare peer")
    # Overhead allowance covers the nonce, tag and JSON header.
    if sealed_len > max_bytes + 65536:
        raise PayloadTooLarge(f"peer announced {sealed_len} bytes")

    return _open(open_sealed(key, _recv_exactly(sock, sealed_len), aad=MAGIC))


def decode_frame(frame: bytes, key: bytes, max_bytes: int) -> Message:
    """Decode one whole frame held in memory."""
    if len(frame) < HEADER_STRUCT.size:
        raise ProtocolError("frame is too short")
    magic, sealed_len = HEADER_STRUCT.unpack(frame[: HEADER_STRUCT.size])
    if magic != MAGIC:
        raise ProtocolError(f"bad magic {magic!r} - not a MacWinShare frame")
    if sealed_len > max_bytes + 65536:
        raise PayloadTooLarge(f"frame announces {sealed_len} bytes")
    if len(frame) != HEADER_STRUCT.size + sealed_len:
        raise ProtocolError("frame length does not match its header")
    return _open(open_sealed(key, frame[HEADER_STRUCT.size :], aad=MAGIC))


def _open(plaintext: bytes) -> Message:
    (header_len,) = LEN_STRUCT.unpack(plaintext[: LEN_STRUCT.size])
    start = LEN_STRUCT.size
    header = json.loads(plaintext[start : start + header_len].decode("utf-8"))
    body = plaintext[start + header_len :]

    mtype = header.pop("type", None)
    if not isinstance(mtype, str):
        raise ProtocolError("message header has no type")
    return Message(type=mtype, header=header, body=body)


def write_message(sock: socket.socket, msg: Message, key: bytes) -> None:
    """Write a message to the socket. encode() handles stamping automatically."""
    sock.sendall(encode(msg, key))
