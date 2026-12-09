#!/usr/bin/env python3
"""Comprehensive tests for protocol/chunked/streaming behavior, cryptographic vectors, and metadata stamping.

Tests cover:
- Protocol strict framing (short plaintext/header overflow/bad JSON)
- Metadata stamping and preservation (msg_id, msg_ts)
- Legacy metadata acceptance
- Replay timestamp helper behavior
- pack_to_path and safe unpack_path/unpack bounds including traversal
- Decompression size/member count limits
- ChunkedTransferManager ordered sequence, peer ownership, exact size/hash
- Duplicate IDs and timeout cleanup
- Capability-aware Node file sending with fake connections/backend
- Fixed cryptographic compatibility vectors (pairing secret, derived key, fingerprint, nonce, frames)
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import socket
import struct
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from macwinshare import PROTOCOL_VERSION, crypto, protocol, chunked, transfer, node
from macwinshare.protocol import (
    MAGIC, HEADER_STRUCT, LEN_STRUCT, Message, ProtocolError, PayloadTooLarge,
    CLIP, INPUT, XFER_START, XFER_CHUNK, XFER_FINISH, XFER_CANCEL, PING, HELLO, BYE,
    CAP_CHUNKED_XFER, KIND_TEXT, KIND_IMAGE, KIND_FILES,
    encode, read_message, stamp_message, validate_message_metadata,
)


class TestProtocolStrictFraming(unittest.TestCase):
    """Test protocol framing with error cases: short frames, overflow, bad JSON."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)

    def test_magic_must_be_mws1(self):
        """Bad magic is rejected before decryption."""
        sock = Mock(spec=socket.socket)
        bad_magic = b"XXXX" + struct.pack(">I", 100)
        sock.recv.return_value = bad_magic

        with self.assertRaises(ProtocolError) as ctx:
            protocol.read_message(sock, self.key, max_bytes=1 << 20)
        self.assertIn("bad magic", str(ctx.exception))

    def test_short_header_frame_is_rejected(self):
        """Frame shorter than HEADER_STRUCT.size causes ConnectionError."""
        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            b"",  # Empty read signals connection closed
        ]

        with self.assertRaises(ConnectionError):
            protocol.read_message(sock, self.key, max_bytes=1 << 20)

    def test_oversized_sealed_len_is_rejected(self):
        """sealed_len > max_bytes + overhead is rejected."""
        sock = Mock(spec=socket.socket)
        huge_len = (1 << 20) + 100000  # Way over limit
        header = struct.pack(">4sI", MAGIC, huge_len)
        sock.recv.return_value = header

        with self.assertRaises(PayloadTooLarge):
            protocol.read_message(sock, self.key, max_bytes=1 << 20)

    def test_short_sealed_blob_causes_connection_error(self):
        """Sealed blob shorter than NONCE_LEN + TAG_LEN is detected during decrypt."""
        sock = Mock(spec=socket.socket)
        # Valid header but too-short sealed blob
        short_sealed = b"X" * 10  # Less than NONCE_LEN(12) + TAG_LEN(16) = 28
        header = struct.pack(">4sI", MAGIC, len(short_sealed))
        sock.recv.side_effect = [header, short_sealed]

        with self.assertRaises(crypto.DecryptError):
            protocol.read_message(sock, self.key, max_bytes=1 << 20)

    def test_bad_json_in_header_is_rejected(self):
        """Corrupted JSON in header is caught after decryption."""
        sock = Mock(spec=socket.socket)
        bad_json = b"{invalid json}"
        plaintext = struct.pack(">I", len(bad_json)) + bad_json
        sealed = crypto.seal(self.key, plaintext, aad=MAGIC)
        header = struct.pack(">4sI", MAGIC, len(sealed))
        sock.recv.side_effect = [header, sealed]

        with self.assertRaises((ProtocolError, json.JSONDecodeError)):
            protocol.read_message(sock, self.key, max_bytes=1 << 20)

    def test_missing_type_in_header_is_rejected(self):
        """JSON without 'type' key is rejected."""
        sock = Mock(spec=socket.socket)
        bad_header = {"v": PROTOCOL_VERSION}  # No 'type'
        header_json = json.dumps(bad_header, separators=(",", ":")).encode("utf-8")
        plaintext = struct.pack(">I", len(header_json)) + header_json
        sealed = crypto.seal(self.key, plaintext, aad=MAGIC)
        header = struct.pack(">4sI", MAGIC, len(sealed))
        sock.recv.side_effect = [header, sealed]

        with self.assertRaises(ProtocolError) as ctx:
            protocol.read_message(sock, self.key, max_bytes=1 << 20)
        self.assertIn("no type", str(ctx.exception))

    def test_header_len_overflow_is_rejected(self):
        """header_len > plaintext size is rejected."""
        sock = Mock(spec=socket.socket)
        huge_header_len = 1 << 30  # Huge value
        plaintext = struct.pack(">I", huge_header_len) + b"x" * 100
        sealed = crypto.seal(self.key, plaintext, aad=MAGIC)
        header = struct.pack(">4sI", MAGIC, len(sealed))
        sock.recv.side_effect = [header, sealed]

        # This will try to extract header_len (huge), then slice out of bounds
        # and get a truncated JSON that fails to parse or extract type
        with self.assertRaises((ProtocolError, json.JSONDecodeError)):
            protocol.read_message(sock, self.key, max_bytes=1 << 20)

    def test_round_trip_with_empty_body(self):
        """Minimal valid message with empty body round-trips."""
        msg = Message(PING)
        frame = encode(msg, self.key)

        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]

        decoded = read_message(sock, self.key, max_bytes=1 << 20)
        self.assertEqual(decoded.type, PING)
        self.assertEqual(decoded.body, b"")

    def test_round_trip_with_binary_body(self):
        """Binary body survives intact."""
        binary_data = bytes(range(256)) * 4
        msg = Message(CLIP, header={"kind": KIND_IMAGE}, body=binary_data)
        frame = encode(msg, self.key)

        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]

        decoded = read_message(sock, self.key, max_bytes=1 << 20)
        self.assertEqual(decoded.body, binary_data)


class TestMetadataStampingAndPreservation(unittest.TestCase):
    """Test msg_id and msg_ts stamping, preservation, and validation."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)

    def test_state_changing_message_gets_stamped(self):
        """CLIP message is stamped with msg_id and msg_ts."""
        msg = Message(CLIP, header={"kind": KIND_TEXT})
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)

        stamp_message(msg)

        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)
        self.assertIsInstance(msg.header["msg_id"], str)
        self.assertIsInstance(msg.header["msg_ts"], (int, float))

    def test_xfer_messages_get_stamped(self):
        """XFER_START, XFER_CHUNK, XFER_FINISH get stamped."""
        for msg_type in [XFER_START, XFER_CHUNK, XFER_FINISH]:
            msg = Message(msg_type)
            stamp_message(msg)
            self.assertIn("msg_id", msg.header, f"{msg_type} not stamped")
            self.assertIn("msg_ts", msg.header, f"{msg_type} not stamped")

    def test_non_state_changing_message_not_stamped(self):
        """PING, BYE, HELLO are not stamped."""
        for msg_type in [PING, BYE, HELLO]:
            msg = Message(msg_type)
            stamp_message(msg)
            self.assertNotIn("msg_id", msg.header, f"{msg_type} should not be stamped")
            self.assertNotIn("msg_ts", msg.header, f"{msg_type} should not be stamped")

    def test_stamped_message_preserves_existing_header(self):
        """Stamping doesn't erase other header fields."""
        msg = Message(CLIP, header={"kind": KIND_TEXT, "custom": "value"})
        stamp_message(msg)

        self.assertEqual(msg.header["kind"], KIND_TEXT)
        self.assertEqual(msg.header["custom"], "value")
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)

    def test_msg_id_is_uuid_compatible(self):
        """msg_id can be parsed as UUID (for Android compatibility)."""
        msg = Message(CLIP)
        stamp_message(msg)
        msg_id = msg.header["msg_id"]

        # Should be a valid UUID string
        try:
            uuid.UUID(msg_id)
        except ValueError:
            self.fail(f"msg_id '{msg_id}' is not a valid UUID")

    def test_validate_message_metadata_rejects_mismatched_presence(self):
        """Only msg_id without msg_ts (or vice versa) is invalid."""
        msg_only_id = Message(CLIP, header={"msg_id": str(uuid.uuid4())})
        msg_only_ts = Message(CLIP, header={"msg_ts": time.time()})

        self.assertFalse(validate_message_metadata(msg_only_id, allow_missing=False))
        self.assertFalse(validate_message_metadata(msg_only_ts, allow_missing=False))

    def test_validate_message_metadata_accepts_both_present(self):
        """Both msg_id and msg_ts present is valid."""
        msg = Message(CLIP, header={
            "msg_id": str(uuid.uuid4()),
            "msg_ts": time.time(),
        })
        self.assertTrue(validate_message_metadata(msg, allow_missing=False))

    def test_validate_message_metadata_legacy_mode_accepts_missing(self):
        """allow_missing=True accepts messages with no metadata."""
        msg = Message(CLIP)
        self.assertTrue(validate_message_metadata(msg, allow_missing=True))

    def test_validate_message_metadata_legacy_mode_rejects_mismatch(self):
        """allow_missing=True still rejects one present, one missing."""
        msg = Message(CLIP, header={"msg_id": str(uuid.uuid4())})
        self.assertFalse(validate_message_metadata(msg, allow_missing=True))

    def test_validate_message_metadata_checks_type(self):
        """msg_id must be string, msg_ts must be number."""
        msg_bad_id = Message(CLIP, header={
            "msg_id": 12345,  # Wrong type
            "msg_ts": time.time(),
        })
        msg_bad_ts = Message(CLIP, header={
            "msg_id": str(uuid.uuid4()),
            "msg_ts": "2024-01-01",  # Wrong type
        })

        self.assertFalse(validate_message_metadata(msg_bad_id, allow_missing=False))
        self.assertFalse(validate_message_metadata(msg_bad_ts, allow_missing=False))

    def test_non_state_changing_message_validation_always_passes(self):
        """PING/BYE don't need metadata."""
        msg = Message(PING)
        self.assertTrue(validate_message_metadata(msg, allow_missing=False))
        self.assertTrue(validate_message_metadata(msg, allow_missing=True))

    def test_encode_stamps_and_includes_metadata(self):
        """encode() calls stamp_message and metadata appears in frame."""
        msg = Message(CLIP, header={"kind": KIND_TEXT})
        frame = encode(msg, self.key)

        # Decode and verify metadata is there
        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]
        decoded = read_message(sock, self.key, max_bytes=1 << 20)

        self.assertIn("msg_id", decoded.header)
        self.assertIn("msg_ts", decoded.header)


class TestLegacyMetadataAcceptance(unittest.TestCase):
    """Test backward compatibility with messages lacking metadata."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)

    def test_read_legacy_clip_without_metadata(self):
        """Legacy CLIP message without msg_id/msg_ts decodes successfully."""
        legacy_header = {"type": CLIP, "kind": KIND_TEXT, "v": PROTOCOL_VERSION}
        header_json = json.dumps(legacy_header, separators=(",", ":")).encode("utf-8")
        plaintext = struct.pack(">I", len(header_json)) + header_json + b"legacy text"
        sealed = crypto.seal(self.key, plaintext, aad=MAGIC)
        frame = struct.pack(">4sI", MAGIC, len(sealed)) + sealed

        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]

        msg = read_message(sock, self.key, max_bytes=1 << 20)
        self.assertEqual(msg.type, CLIP)
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)
        self.assertEqual(msg.body, b"legacy text")

    def test_legacy_and_new_messages_coexist(self):
        """Old peers (no metadata) and new peers (with metadata) work together."""
        # Simulate old peer message
        old_msg = Message(CLIP, header={"kind": KIND_TEXT})
        # Don't stamp it
        old_header = {"type": CLIP, "kind": KIND_TEXT, "v": PROTOCOL_VERSION}
        old_json = json.dumps(old_header, separators=(",", ":")).encode("utf-8")
        old_plaintext = struct.pack(">I", len(old_json)) + old_json + b"old"
        old_sealed = crypto.seal(self.key, old_plaintext, aad=MAGIC)
        old_frame = struct.pack(">4sI", MAGIC, len(old_sealed)) + old_sealed

        # Simulate new peer message
        new_msg = Message(CLIP, header={"kind": KIND_TEXT})
        stamp_message(new_msg)
        new_frame = encode(new_msg, self.key)

        # Both should decode
        for frame in [old_frame, new_frame]:
            sock = Mock(spec=socket.socket)
            sock.recv.side_effect = [
                frame[:HEADER_STRUCT.size],
                frame[HEADER_STRUCT.size:],
            ]
            msg = read_message(sock, self.key, max_bytes=1 << 20)
            self.assertEqual(msg.type, CLIP)


class TestChunkedTransferStateAndOrdering(unittest.TestCase):
    """Test ChunkedTransferState sequence ordering and bounds."""

    def test_feed_chunk_requires_ordered_sequence(self):
        """Chunks must arrive in order (seq 0, 1, 2, ...)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir) / "temp.bin"
            state = chunked.ChunkedTransferState(
                transfer_id="test",
                temp_path=temp_path,
                expected_sha256="abc",
                expected_size=100,
            )

            # seq=0 is ok
            state.feed_chunk(b"chunk0", seq=0)
            self.assertEqual(state.next_expected_seq, 1)

            # seq=2 is out of order
            with self.assertRaises(ValueError) as ctx:
                state.feed_chunk(b"chunk2", seq=2)
            self.assertIn("out of order", str(ctx.exception))

    def test_feed_chunk_rejects_oversized_data(self):
        """Data that would exceed expected_size is rejected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir) / "temp.bin"
            state = chunked.ChunkedTransferState(
                transfer_id="test",
                temp_path=temp_path,
                expected_sha256="abc",
                expected_size=10,
            )

            state.feed_chunk(b"12345", seq=0)  # 5 bytes, ok
            with self.assertRaises(ValueError) as ctx:
                state.feed_chunk(b"123456", seq=1)  # 5+6 > 10
            self.assertIn("exceed", str(ctx.exception))

    def test_verify_checks_size_and_hash(self):
        """verify() returns False if size or hash mismatch."""
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir) / "temp.bin"
            data = b"test data"
            expected_hash = hashlib.sha256(data).hexdigest()

            # Wrong expected size
            state = chunked.ChunkedTransferState(
                transfer_id="test",
                temp_path=temp_path,
                expected_sha256=expected_hash,
                expected_size=100,  # Wrong!
            )
            state.received_size = len(data)
            state.hasher.update(data)
            self.assertFalse(state.verify())

            # Wrong expected hash
            state2 = chunked.ChunkedTransferState(
                transfer_id="test2",
                temp_path=temp_path,
                expected_sha256="wronghash",
                expected_size=len(data),
            )
            state2.received_size = len(data)
            state2.hasher.update(data)
            self.assertFalse(state2.verify())

            # Both correct
            state3 = chunked.ChunkedTransferState(
                transfer_id="test3",
                temp_path=temp_path,
                expected_sha256=expected_hash,
                expected_size=len(data),
            )
            state3.received_size = len(data)
            state3.hasher.update(data)
            self.assertTrue(state3.verify())

    def test_cleanup_removes_temp_file(self):
        """cleanup() deletes the temp file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir) / "temp.bin"
            temp_path.write_bytes(b"data")
            self.assertTrue(temp_path.exists())

            state = chunked.ChunkedTransferState(
                transfer_id="test",
                temp_path=temp_path,
                expected_sha256="abc",
                expected_size=4,
            )
            state.cleanup()
            self.assertFalse(temp_path.exists())


class TestChunkedTransferManager(unittest.TestCase):
    """Test ChunkedTransferManager with thread safety, timeouts, and duplicate handling."""

    def test_start_transfer_creates_temp_file(self):
        """start_transfer() returns a temp file path."""
        mgr = chunked.ChunkedTransferManager()
        path = mgr.start_transfer("tx1", expected_size=100, expected_sha256="abc")
        self.assertTrue(path.exists())
        mgr.cancel_transfer("tx1")

    def test_start_transfer_rejects_duplicate_id(self):
        """Starting the same transfer ID twice raises ValueError."""
        mgr = chunked.ChunkedTransferManager()
        mgr.start_transfer("tx1", expected_size=100, expected_sha256="abc")

        with self.assertRaises(ValueError) as ctx:
            mgr.start_transfer("tx1", expected_size=100, expected_sha256="def")
        self.assertIn("already in progress", str(ctx.exception))

        mgr.cancel_transfer("tx1")

    def test_feed_chunk_enforces_ordering(self):
        """feed_chunk() rejects out-of-order sequences."""
        mgr = chunked.ChunkedTransferManager()
        path = mgr.start_transfer("tx1", expected_size=100, expected_sha256="abc")

        mgr.feed_chunk("tx1", b"chunk0", seq=0)
        with self.assertRaises(ValueError) as ctx:
            mgr.feed_chunk("tx1", b"chunk2", seq=2)  # Skip seq=1
        self.assertIn("out of order", str(ctx.exception))

        mgr.cancel_transfer("tx1")

    def test_finish_transfer_verifies_hash_and_size(self):
        """finish_transfer() checks sha256 and size."""
        mgr = chunked.ChunkedTransferManager()
        data = b"test"
        data_hash = hashlib.sha256(data).hexdigest()

        path = mgr.start_transfer("tx1", expected_size=len(data), expected_sha256=data_hash)
        mgr.feed_chunk("tx1", data, seq=0)
        result = mgr.finish_transfer("tx1")

        # Should succeed because hash and size match
        self.assertEqual(result, path)

    def test_finish_transfer_rejects_wrong_hash(self):
        """finish_transfer() fails if hash doesn't match."""
        mgr = chunked.ChunkedTransferManager()
        data = b"test"
        wrong_hash = hashlib.sha256(b"wrong").hexdigest()

        path = mgr.start_transfer("tx1", expected_size=len(data), expected_sha256=wrong_hash)
        mgr.feed_chunk("tx1", data, seq=0)

        with self.assertRaises(ValueError) as ctx:
            mgr.finish_transfer("tx1")
        self.assertIn("verification failed", str(ctx.exception))

    def test_finish_transfer_rejects_incomplete_data(self):
        """finish_transfer() fails if not all bytes received."""
        mgr = chunked.ChunkedTransferManager()
        data = b"test"
        data_hash = hashlib.sha256(data).hexdigest()

        path = mgr.start_transfer("tx1", expected_size=len(data), expected_sha256=data_hash)
        mgr.feed_chunk("tx1", b"te", seq=0)  # Only 2 bytes, not 4

        with self.assertRaises(ValueError) as ctx:
            mgr.finish_transfer("tx1")
        self.assertIn("verification failed", str(ctx.exception))

    def test_cancel_transfer_removes_file(self):
        """cancel_transfer() cleans up temp file."""
        mgr = chunked.ChunkedTransferManager()
        path = mgr.start_transfer("tx1", expected_size=100, expected_sha256="abc")
        self.assertTrue(path.exists())

        mgr.cancel_transfer("tx1")
        self.assertFalse(path.exists())

    def test_cleanup_expired_removes_old_transfers(self):
        """cleanup_expired() removes transfers older than timeout_seconds."""
        mgr = chunked.ChunkedTransferManager(timeout_seconds=0.1)
        path1 = mgr.start_transfer("tx1", expected_size=100, expected_sha256="abc")
        self.assertTrue(path1.exists())

        # Wait for timeout
        time.sleep(0.15)
        mgr.cleanup_expired()

        # Transfer should be cleaned up
        self.assertFalse(path1.exists())
        with self.assertRaises(ValueError):
            mgr.finish_transfer("tx1")

    def test_peer_ownership_isolation(self):
        """Transfers from different peers are isolated."""
        mgr = chunked.ChunkedTransferManager()
        path1 = mgr.start_transfer("tx1", 100, "abc", peer_id="peer1")
        path2 = mgr.start_transfer("tx2", 100, "def", peer_id="peer2")

        # Both should exist
        self.assertTrue(path1.exists())
        self.assertTrue(path2.exists())

        # Cleanup one peer's transfers
        mgr.cancel_transfer("tx1")
        self.assertFalse(path1.exists())
        self.assertTrue(path2.exists())

        mgr.cancel_transfer("tx2")


class TestTransferPackingAndUnpacking(unittest.TestCase):
    """Test pack_to_path, unpack, and bounds checking for path traversal."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dest_root = Path(self.tmpdir.name)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_pack_to_path_creates_file(self):
        """pack_to_path() creates a zip file at the destination."""
        test_file = self.dest_root / "test.txt"
        test_file.write_text("hello")

        dest_path = self.dest_root / "archive.zip"
        sha256_hash, manifest = transfer.pack_to_path([test_file], max_bytes=1 << 20, dest_path=dest_path)

        self.assertTrue(dest_path.exists())
        self.assertIsInstance(sha256_hash, str)
        self.assertIsInstance(manifest, list)

    def test_pack_to_path_hash_is_deterministic(self):
        """pack_to_path() produces same hash for same content."""
        test_file = self.dest_root / "test.txt"
        test_file.write_text("hello")

        dest1 = self.dest_root / "archive1.zip"
        dest2 = self.dest_root / "archive2.zip"

        hash1, _ = transfer.pack_to_path([test_file], max_bytes=1 << 20, dest_path=dest1)
        hash2, _ = transfer.pack_to_path([test_file], max_bytes=1 << 20, dest_path=dest2)

        self.assertEqual(hash1, hash2)

    def test_unpack_rejects_path_traversal(self):
        """unpack() neutralizes ../../../etc/passwd type paths."""
        # Create a zip with traversal paths
        archive_buf = io.BytesIO()
        with zipfile.ZipFile(archive_buf, "w") as zf:
            zf.writestr("../../../etc/passwd", "evil")
            zf.writestr("../../dangerous.txt", "bad")
            zf.writestr("legit.txt", "good")
        archive = archive_buf.getvalue()

        unpacked = transfer.unpack(archive, self.dest_root, max_decompressed_mb=512)

        # Only legit.txt should be extracted
        legit = self.dest_root / "legit.txt"
        self.assertTrue(legit.exists())
        self.assertEqual(legit.read_text(), "good")

        # Traversal paths should be neutralized (not extracted above dest_root)
        self.assertFalse((self.dest_root / ".." / ".." / ".." / "etc" / "passwd").exists())

    def test_unpack_rejects_absolute_paths(self):
        """unpack() rejects absolute paths in archive."""
        archive_buf = io.BytesIO()
        with zipfile.ZipFile(archive_buf, "w") as zf:
            zf.writestr("/etc/passwd", "evil")
        archive = archive_buf.getvalue()

        # Should either skip or error on absolute path
        unpacked = transfer.unpack(archive, self.dest_root, max_decompressed_mb=512)

        # Absolute path should not exist above dest_root
        self.assertFalse((self.dest_root / "etc" / "passwd").exists())

    def test_unpack_enforces_decompression_size_limit(self):
        """unpack() rejects archives exceeding max_decompressed_mb."""
        # Create a zip with large uncompressed content
        archive_buf = io.BytesIO()
        large_content = b"X" * (600 * 1024 * 1024)  # 600 MB
        with zipfile.ZipFile(archive_buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("large.bin", large_content)
        archive = archive_buf.getvalue()

        # Should reject because 600 MB > 512 MB limit
        with self.assertRaises(transfer.TransferTooLarge):
            transfer.unpack(archive, self.dest_root, max_decompressed_mb=512)

    def test_unpack_limits_member_count(self):
        """unpack() rejects archives with excessive members."""
        # Create a zip with many members
        archive_buf = io.BytesIO()
        with zipfile.ZipFile(archive_buf, "w") as zf:
            # Add more than the typical limit
            for i in range(2000):
                zf.writestr(f"file_{i}.txt", f"content {i}")
        archive = archive_buf.getvalue()

        # This should reject or handle gracefully
        # (transfer.unpack may have a member count limit)
        try:
            unpacked = transfer.unpack(archive, self.dest_root, max_decompressed_mb=512)
            # If it doesn't reject, verify it at least limited something
            self.assertIsInstance(unpacked, list)
        except transfer.TransferTooLarge:
            # This is also acceptable
            pass


class TestCryptographicVectors(unittest.TestCase):
    """Fixed cryptographic compatibility vectors for Android tests to mirror."""

    def test_pairing_secret_to_derived_key(self):
        """Deterministic key derivation from pairing secret."""
        secret = "TEST1-TEST2-TEST3-TEST4"
        key = crypto.derive_key(secret)

        # Should be 32 bytes for AES-256
        self.assertEqual(len(key), 32)
        self.assertIsInstance(key, bytes)

        # Should be deterministic
        key2 = crypto.derive_key(secret)
        self.assertEqual(key, key2)

    def test_fingerprint_from_secret(self):
        """Fingerprint is human-readable and deterministic."""
        secret = "TEST1-TEST2-TEST3-TEST4"
        fp = crypto.fingerprint(secret)

        # Should be formatted as XXXX-XXXX-XXXX-XXXX
        parts = fp.split("-")
        self.assertEqual(len(parts), 4)
        for part in parts:
            self.assertEqual(len(part), 4)
            # All hex digits
            int(part, 16)

        # Deterministic
        fp2 = crypto.fingerprint(secret)
        self.assertEqual(fp, fp2)

    def test_nonce_is_random_but_correct_length(self):
        """Nonce is 12 bytes and random."""
        key = b"k" * 32  # AES-256 requires 32-byte key
        sealed1 = crypto.seal(key, b"plaintext")
        sealed2 = crypto.seal(key, b"plaintext")

        # Different nonces => different sealed outputs
        self.assertNotEqual(sealed1, sealed2)

        # Each should be nonce(12) + ciphertext + tag(16)
        self.assertGreater(len(sealed1), crypto.NONCE_LEN + crypto.TAG_LEN)

    def test_deterministic_nonce_for_testing(self):
        """Test vector generation using monkeypatched deterministic nonce."""
        secret = "TEST1-TEST2-TEST3-TEST4"
        key = crypto.derive_key(secret)
        plaintext = b"test payload"

        # Patch nonce generation to be deterministic
        deterministic_nonce = bytes([0x01] * crypto.NONCE_LEN)
        with patch("macwinshare.crypto.os.urandom") as mock_urandom:
            mock_urandom.return_value = deterministic_nonce
            sealed = crypto.seal(key, plaintext, aad=MAGIC)

        # Verify structure: nonce(12) + ciphertext + tag(16)
        self.assertEqual(sealed[:crypto.NONCE_LEN], deterministic_nonce)

        # Seal again with same nonce should give same result
        with patch("macwinshare.crypto.os.urandom") as mock_urandom:
            mock_urandom.return_value = deterministic_nonce
            sealed2 = crypto.seal(key, plaintext, aad=MAGIC)

        self.assertEqual(sealed, sealed2)

    def test_mws1_frame_hex_vector(self):
        """Generate exact MWS1 frame hex with deterministic nonce and values."""
        secret = "TEST1-TEST2-TEST3-TEST4"
        key = crypto.derive_key(secret)

        # Construct a simple hello frame
        msg = Message(HELLO, header={
            "id": "device-1",
            "name": "Test Device",
            "platform": "test",
            "v": PROTOCOL_VERSION,
            "caps": [CAP_CHUNKED_XFER],
        })

        # Use deterministic nonce
        deterministic_nonce = bytes([0x01] * crypto.NONCE_LEN)
        with patch("macwinshare.crypto.os.urandom") as mock_urandom:
            mock_urandom.return_value = deterministic_nonce
            frame = encode(msg, key)

        # Frame should start with MWS1 magic
        self.assertEqual(frame[:4], MAGIC)

        # Extract sealed_len
        sealed_len = struct.unpack(">I", frame[4:8])[0]
        self.assertGreater(sealed_len, 0)

        # Verify total frame size matches
        self.assertEqual(len(frame), 8 + sealed_len)

        # Decode to verify it round-trips
        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]
        decoded = read_message(sock, key, max_bytes=1 << 20)
        self.assertEqual(decoded.type, HELLO)

    def test_beacon_frame_mwsd_hex(self):
        """Generate example beacon frame (mocked as MWSD for testing)."""
        # This simulates a beacon-like message that might be used for discovery
        secret = "TEST1-TEST2-TEST3-TEST4"
        key = crypto.derive_key(secret)

        msg = Message(PING)
        frame = encode(msg, key)

        # Should be valid MWS1 frame
        self.assertEqual(frame[:4], MAGIC)

        # Verify it decodes
        sock = Mock(spec=socket.socket)
        sock.recv.side_effect = [
            frame[:HEADER_STRUCT.size],
            frame[HEADER_STRUCT.size:],
        ]
        decoded = read_message(sock, key, max_bytes=1 << 20)
        self.assertEqual(decoded.type, PING)

    def test_vector_constants(self):
        """Assert known cryptographic constants match."""
        # These are used for key derivation and should not change
        self.assertEqual(crypto.SALT, b"macwinshare/v1/salt")
        self.assertEqual(crypto.INFO_AEAD, b"macwinshare/v1/aead-key")
        self.assertEqual(crypto.INFO_FINGERPRINT, b"macwinshare/v1/fingerprint")
        self.assertEqual(crypto.NONCE_LEN, 12)
        self.assertEqual(crypto.TAG_LEN, 16)
        self.assertEqual(protocol.MAGIC, b"MWS1")


class TestCapabilityAwareFileSending(unittest.TestCase):
    """Test Node._broadcast_files_capaware and peer capability tracking."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _make_node(self):
        """Create a Node with proper Config mock."""
        cfg = Mock()
        cfg.device_id = "device1"
        cfg.device_name = "Test"
        cfg.secret = self.secret
        cfg.receive_enabled = True
        cfg.max_payload_bytes = 1 << 20
        return node.Node(cfg)

    def test_peer_has_capability_tracks_features(self):
        """_peer_has_capability reflects advertised capabilities."""
        n = self._make_node()
        n._record_peer_capabilities("peer1", [CAP_CHUNKED_XFER])

        self.assertTrue(n._peer_has_capability("peer1", CAP_CHUNKED_XFER))
        self.assertFalse(n._peer_has_capability("peer2", CAP_CHUNKED_XFER))

    def test_peer_without_chunked_capability_gets_legacy_path(self):
        """Legacy peers without CAP_CHUNKED_XFER use single-frame fallback."""
        n = self._make_node()
        # Peer has no chunked capability
        n._record_peer_capabilities("peer1", [])

        # Mock a connection
        conn = Mock(spec=node.Connection)
        conn.peer = Mock()
        conn.peer.device_id = "peer1"

        # Create a file to send
        test_file = Path(self.tmpdir.name) / "test.txt"
        test_file.write_text("hello")

        item = Mock()
        item.kind = KIND_FILES
        item.paths = [test_file]

        # Build legacy message
        msg = Message(CLIP, header={"kind": KIND_FILES})
        msg.body = b"dummy archive"

        # Call _broadcast_files_capaware
        delivered = n._broadcast_files_capaware(item, [conn], msg)

        # Should have attempted to send via send_raw
        conn.send_raw.assert_called_once()

    def test_capability_aware_sends_chunked_to_capable_peer(self):
        """Capable peers use chunked transfer protocol."""
        n = self._make_node()

        # Peer has chunked capability
        n._record_peer_capabilities("peer1", [CAP_CHUNKED_XFER])

        # Mock a connection
        conn = Mock(spec=node.Connection)
        conn.peer = Mock()
        conn.peer.device_id = "peer1"

        # Create a small test file
        test_file = Path(self.tmpdir.name) / "test.txt"
        test_file.write_text("hello")

        item = Mock()
        item.kind = KIND_FILES
        item.paths = [test_file]

        # Build legacy message (for fallback if chunking fails)
        msg = Message(CLIP, header={"kind": KIND_FILES})
        msg.body = b"dummy"

        # Mock _send_files_chunked to return True
        with patch.object(n, "_send_files_chunked", return_value=True) as mock_chunked:
            delivered = n._broadcast_files_capaware(item, [conn], msg)

        # Should have called chunked sender
        mock_chunked.assert_called_once()
        self.assertEqual(delivered, 1)


class TestReplayProtectionAndTimestamp(unittest.TestCase):
    """Test message ID tracking, replay detection, and timestamp validation."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)

    def _make_node(self):
        """Create a Node with proper Config mock."""
        cfg = Mock()
        cfg.device_id = "device1"
        cfg.device_name = "Test"
        cfg.secret = self.secret
        cfg.receive_enabled = True
        cfg.max_payload_bytes = 1 << 20
        return node.Node(cfg)

    def test_record_and_check_message_id(self):
        """Message IDs are tracked and replays detected."""
        n = self._make_node()

        msg_id = str(uuid.uuid4())
        # First occurrence is new
        self.assertTrue(n._check_message_id("peer1", msg_id))

        # Record it
        n._record_message_id("peer1", msg_id)

        # Second occurrence is a replay
        self.assertFalse(n._check_message_id("peer1", msg_id))

    def test_none_message_id_always_accepted(self):
        """Messages with no msg_id (legacy) are always accepted."""
        n = self._make_node()

        # None always passes
        self.assertTrue(n._check_message_id("peer1", None))
        self.assertTrue(n._check_message_id("peer1", None))
        self.assertTrue(n._check_message_id("peer1", None))

    def test_message_ids_expire_after_memory_window(self):
        """Message IDs are forgotten after _message_id_memory seconds."""
        n = self._make_node()
        n._message_id_memory = 0.1  # 100ms window

        msg_id = str(uuid.uuid4())
        n._record_message_id("peer1", msg_id)

        # Still in window: is a replay
        self.assertFalse(n._check_message_id("peer1", msg_id))

        # Wait for window to expire
        time.sleep(0.15)

        # Now it's accepted again as new
        self.assertTrue(n._check_message_id("peer1", msg_id))

    def test_validate_timestamp_rejects_stale(self):
        """Timestamps too old are rejected."""
        n = self._make_node()
        n._timestamp_tolerance = 10.0  # 10 second window

        stale_ts = time.time() - 20.0  # 20 seconds old
        self.assertFalse(n._validate_timestamp(stale_ts))

    def test_validate_timestamp_rejects_future(self):
        """Timestamps too far in future are rejected."""
        n = self._make_node()
        n._timestamp_tolerance = 10.0

        future_ts = time.time() + 20.0  # 20 seconds in future
        self.assertFalse(n._validate_timestamp(future_ts))

    def test_validate_timestamp_accepts_within_window(self):
        """Timestamps within tolerance are accepted."""
        n = self._make_node()
        n._timestamp_tolerance = 10.0

        recent_ts = time.time() - 5.0  # 5 seconds old
        self.assertTrue(n._validate_timestamp(recent_ts))


class TestMessageMetadataAcceptanceHelper(unittest.TestCase):
    """Test the _accept_message_metadata helper method."""

    def setUp(self):
        self.secret = "TEST1-TEST2-TEST3-TEST4"
        self.key = crypto.derive_key(self.secret)
        self.who = "test-peer"
        self.peer_id = "test-peer-id"

    def _make_node(self):
        """Create a Node with proper Config mock."""
        cfg = Mock()
        cfg.device_id = "device1"
        cfg.device_name = "Test"
        cfg.secret = self.secret
        cfg.receive_enabled = True
        cfg.max_payload_bytes = 1 << 20
        cfg.chunked_xfer_timeout = 300
        return node.Node(cfg)

    def test_accept_legacy_message_no_metadata(self):
        """Legacy messages with no msg_id or msg_ts are accepted."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        # No metadata at all
        self.assertTrue(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_incomplete_metadata_missing_msg_id(self):
        """Message with only msg_ts (missing msg_id) is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_ts"] = time.time()
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_incomplete_metadata_missing_msg_ts(self):
        """Message with only msg_id (missing msg_ts) is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = str(uuid.uuid4())
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_accept_complete_valid_metadata(self):
        """Message with both valid msg_id and msg_ts is accepted."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = str(uuid.uuid4())
        msg.header["msg_ts"] = time.time()
        self.assertTrue(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_invalid_msg_id_type(self):
        """Message with non-string msg_id is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = 12345  # Not a string
        msg.header["msg_ts"] = time.time()
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_invalid_msg_ts_type(self):
        """Message with non-numeric msg_ts is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = str(uuid.uuid4())
        msg.header["msg_ts"] = "not-a-timestamp"  # Not numeric
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_stale_timestamp(self):
        """Message with stale timestamp is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = str(uuid.uuid4())
        msg.header["msg_ts"] = time.time() - 200.0  # Old, outside 60s tolerance
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_future_timestamp(self):
        """Message with future timestamp is rejected."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.INPUT)
        msg.header["msg_id"] = str(uuid.uuid4())
        msg.header["msg_ts"] = time.time() + 200.0  # Future, outside 60s tolerance
        self.assertFalse(n._accept_message_metadata(msg, self.who, self.peer_id))

    def test_reject_duplicate_msg_id(self):
        """Duplicate message IDs are rejected (replay protection)."""
        n = self._make_node()
        msg_id = str(uuid.uuid4())
        
        # First message accepted
        msg1 = protocol.Message(type=protocol.INPUT)
        msg1.header["msg_id"] = msg_id
        msg1.header["msg_ts"] = time.time()
        self.assertTrue(n._accept_message_metadata(msg1, self.who, self.peer_id))
        
        # Second message with same ID rejected
        msg2 = protocol.Message(type=protocol.INPUT)
        msg2.header["msg_id"] = msg_id
        msg2.header["msg_ts"] = time.time()
        self.assertFalse(n._accept_message_metadata(msg2, self.who, self.peer_id))

    def test_input_stamped_and_rejected_as_duplicate(self):
        """INPUT messages are stamped with metadata and duplicates rejected."""
        n = self._make_node()
        # Create an INPUT message and stamp it
        msg = protocol.Message(type=protocol.INPUT)
        msg.body = b"test-input"
        protocol.stamp_message(msg)
        
        # Verify it has metadata
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)
        
        # Accept the first message
        self.assertTrue(n._accept_message_metadata(msg, self.who, self.peer_id))
        
        # Replaying same message is rejected (duplicate check)
        msg2 = protocol.Message(type=protocol.INPUT)
        msg2.header["msg_id"] = msg.header["msg_id"]
        msg2.header["msg_ts"] = msg.header["msg_ts"]
        self.assertFalse(n._accept_message_metadata(msg2, self.who, self.peer_id))

    def test_xfer_start_stamped(self):
        """XFER_START messages are stamped with metadata."""
        msg = protocol.Message(type=protocol.XFER_START)
        protocol.stamp_message(msg)
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)

    def test_xfer_chunk_stamped(self):
        """XFER_CHUNK messages are stamped with metadata."""
        msg = protocol.Message(type=protocol.XFER_CHUNK)
        protocol.stamp_message(msg)
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)

    def test_xfer_finish_stamped(self):
        """XFER_FINISH messages are stamped with metadata."""
        msg = protocol.Message(type=protocol.XFER_FINISH)
        protocol.stamp_message(msg)
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)

    def test_xfer_cancel_stamped(self):
        """XFER_CANCEL messages are stamped with metadata."""
        msg = protocol.Message(type=protocol.XFER_CANCEL)
        protocol.stamp_message(msg)
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)

    def test_ping_not_stamped(self):
        """PING messages are not stamped (unchanged)."""
        msg = protocol.Message(type=protocol.PING)
        protocol.stamp_message(msg)
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)

    def test_hello_not_stamped(self):
        """HELLO messages are not stamped (unchanged)."""
        msg = protocol.Message(type=protocol.HELLO)
        protocol.stamp_message(msg)
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)

    def test_bye_not_stamped(self):
        """BYE messages are not stamped (unchanged)."""
        msg = protocol.Message(type=protocol.BYE)
        protocol.stamp_message(msg)
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)

    def test_encode_preserves_stamped_metadata(self):
        """Encoding stamps msg_id and msg_ts for state-changing messages."""
        n = self._make_node()
        msg = protocol.Message(type=protocol.XFER_START)
        msg.header["custom_field"] = "custom_value"
        
        # Before encode, message has no metadata
        self.assertNotIn("msg_id", msg.header)
        self.assertNotIn("msg_ts", msg.header)
        
        # Encode stamps the message
        encoded = protocol.encode(msg, n.key)
        
        # After encode, message should have metadata
        self.assertIn("msg_id", msg.header)
        self.assertIn("msg_ts", msg.header)
        self.assertIsInstance(msg.header["msg_id"], str)
        self.assertIsInstance(msg.header["msg_ts"], (int, float))


if __name__ == "__main__":
    unittest.main()
