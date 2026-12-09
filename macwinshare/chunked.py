"""Chunked transfer support for large files.

Allows streaming large files in multiple messages with incremental verification,
fallback for older peers, and safe temporary file handling.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .util import logger

# Message types for chunked transfers
XFER_START = "xfer_start"
XFER_CHUNK = "xfer_chunk"
XFER_FINISH = "xfer_finish"
XFER_CANCEL = "xfer_cancel"

# Capabilities flag for chunked transfers
CAP_CHUNKED_XFER = "chunked-xfer"


@dataclass
class ChunkedTransferState:
    """Tracks an in-progress chunked transfer with sequence ordering and bounds checking."""

    transfer_id: str
    temp_path: Path
    expected_sha256: str
    expected_size: int
    received_size: int = 0
    hasher: hashlib._hashlib.HASH | None = None
    created_at: float = 0.0
    next_expected_seq: int = 0  # Track sequence number for ordering
    peer_id: str = ""  # Owner peer for isolation

    def __post_init__(self):
        if self.created_at == 0.0:
            self.created_at = time.time()
        if self.hasher is None:
            self.hasher = hashlib.sha256()

    def feed_chunk(self, data: bytes, seq: int) -> None:
        """Add chunk data and update hash, enforcing sequence ordering.
        
        Raises ValueError if sequence number is out of order or data would exceed size.
        """
        if seq != self.next_expected_seq:
            raise ValueError(
                f"chunk sequence out of order: expected {self.next_expected_seq}, got {seq}"
            )
        
        if self.received_size + len(data) > self.expected_size:
            raise ValueError(
                f"chunk would exceed declared size: {self.received_size} + {len(data)} > {self.expected_size}"
            )
        
        if self.hasher:
            self.hasher.update(data)
        self.received_size += len(data)
        self.next_expected_seq += 1

    def verify(self) -> bool:
        """Check size and hash match expectations."""
        if self.received_size != self.expected_size:
            return False
        if self.hasher and self.hasher.hexdigest() != self.expected_sha256:
            return False
        return True

    def cleanup(self) -> None:
        """Remove temporary file if it exists."""
        if self.temp_path.exists():
            try:
                self.temp_path.unlink()
            except OSError:
                pass


class ChunkedTransferManager:
    """Manages in-progress chunked transfers with timeouts, cleanup, and thread safety.
    
    Transfers are scoped to a peer to prevent accidental mixing. The manager is
    thread-safe and periodically cleans up timed-out transfers.
    """

    def __init__(self, timeout_seconds: float = 300.0) -> None:
        self.transfers: dict[str, ChunkedTransferState] = {}
        self.timeout_seconds = timeout_seconds
        self.log = logger()
        self._lock = threading.Lock()
        self._last_cleanup = time.time()
        self._cleanup_interval = 30.0  # Run cleanup every 30 seconds

    def start_transfer(
        self, transfer_id: str, expected_size: int, expected_sha256: str,
        peer_id: str = ""
    ) -> Path:
        """Begin a new chunked transfer, returning temp file path.

        Args:
            transfer_id: Unique transfer identifier
            expected_size: Expected final size in bytes
            expected_sha256: Expected SHA256 hash (hex)
            peer_id: Peer this transfer is from/to (for isolation)

        Raises ValueError if transfer_id already exists.
        """
        with self._lock:
            # Periodic cleanup
            self._do_cleanup_if_needed()
            
            if transfer_id in self.transfers:
                raise ValueError(f"transfer {transfer_id} already in progress")

            fd, temp_path = tempfile.mkstemp(prefix="mws_xfer_", suffix=".tmp")
            try:
                os.close(fd)
            except OSError:
                pass

            state = ChunkedTransferState(
                transfer_id=transfer_id,
                temp_path=Path(temp_path),
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                peer_id=peer_id,
            )
            self.transfers[transfer_id] = state
            self.log.debug(
                "started chunked transfer %s from peer %s: %d bytes, sha256=%s",
                transfer_id,
                peer_id or "(unknown)",
                expected_size,
                expected_sha256,
            )
            return state.temp_path

    def feed_chunk(self, transfer_id: str, data: bytes, seq: int, peer_id: str = "") -> None:
        """Add chunk to an in-progress transfer, enforcing sequence ordering.

        Args:
            transfer_id: Transfer identifier
            data: Chunk data
            seq: Sequence number (must be monotonically increasing)

        Raises ValueError if transfer doesn't exist, seq is out of order, or write fails.
        """
        with self._lock:
            state = self.transfers.get(transfer_id)
            if state is None:
                raise ValueError(f"no such transfer: {transfer_id}")
            if peer_id and state.peer_id and peer_id != state.peer_id:
                raise ValueError(f"transfer {transfer_id} belongs to another peer")
            
            try:
                with state.temp_path.open("ab") as f:
                    f.write(data)
            except OSError as exc:
                state.cleanup()
                del self.transfers[transfer_id]
                raise ValueError(f"failed to write chunk for {transfer_id}: {exc}")
            
            # This enforces sequence ordering and size limits
            try:
                state.feed_chunk(data, seq)
            except ValueError as exc:
                state.cleanup()
                del self.transfers[transfer_id]
                raise ValueError(f"feed_chunk failed for {transfer_id}: {exc}")

    def finish_transfer(self, transfer_id: str, peer_id: str = "") -> Path:
        """Complete a transfer, verifying it and returning the final path.

        Raises ValueError if verification fails or transfer doesn't exist.
        """
        with self._lock:
            state = self.transfers.get(transfer_id)
            if state is None:
                raise ValueError(f"no such transfer: {transfer_id}")
            if peer_id and state.peer_id and peer_id != state.peer_id:
                raise ValueError(f"transfer {transfer_id} belongs to another peer")
            self.transfers.pop(transfer_id)

            if not state.verify():
                state.cleanup()
                raise ValueError(
                    f"transfer {transfer_id} verification failed: "
                    f"expected {state.expected_size} bytes / {state.expected_sha256}, "
                    f"got {state.received_size} bytes"
                )

            self.log.debug("completed chunked transfer %s", transfer_id)
            return state.temp_path

    def cancel_transfer(self, transfer_id: str, peer_id: str = "") -> None:
        """Cancel and clean up a transfer, optionally enforcing its owner."""
        with self._lock:
            state = self.transfers.get(transfer_id)
            if state and peer_id and state.peer_id and peer_id != state.peer_id:
                raise ValueError(f"transfer {transfer_id} belongs to another peer")
            state = self.transfers.pop(transfer_id, None)
            if state:
                state.cleanup()
                self.log.debug("cancelled chunked transfer %s", transfer_id)

    def cleanup_expired(self) -> None:
        """Remove transfers that have timed out. Called periodically by manager."""
        with self._lock:
            self._do_cleanup()

    def _do_cleanup_if_needed(self) -> None:
        """Internal: cleanup if interval has passed (must be called with lock held)."""
        now = time.time()
        if (now - self._last_cleanup) > self._cleanup_interval:
            self._do_cleanup()

    def _do_cleanup(self) -> None:
        """Internal: actually perform cleanup (must be called with lock held)."""
        now = time.time()
        expired = [
            tid
            for tid, state in self.transfers.items()
            if (now - state.created_at) > self.timeout_seconds
        ]
        for tid in expired:
            state = self.transfers.pop(tid)
            state.cleanup()
            self.log.warning("cleaned up expired transfer %s", tid)
        self._last_cleanup = now
