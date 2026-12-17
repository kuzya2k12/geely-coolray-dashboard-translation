#!/usr/bin/env python3
"""SX11 IPK Lab - Python dumper for Geely SX11-A5 internal Code Flash.

On the head unit a tiny DEX bridge is started with
app_process (under /data/local/tmp) to expose the existing vendor HIDL
service and its VHAL response property. This Python file owns the UDS
protocol, safety checks, chunking and recovery state.

Python 3.9+, standard library only. Run:  python sx11_ipk.py --help
"""
from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

VERSION = "1.0.0"
ECU_ID = 0x721
BROADCAST_ID = 0x7DF
BASE = 0x10000000
SIZE = 0x410000
BLOCK = 1024
TOTAL_BLOCKS = SIZE // BLOCK
AGENT_SIZE = 348
AGENT_ADDRESS = 0x28000800
AGENT_CRC32 = 0xF9E7ACE4
APP_HEADER_ADDRESS = 0x10040000
APP_HEADER_BLOCK = (APP_HEADER_ADDRESS - BASE) // BLOCK
CHUNK_BLOCKS = 48
MAX_READ_PASSES = 1000
PACKET_MAGIC = 0x504D44E0
PACKET_SID = 0xE0
PACKET_OVERHEAD = 8
PACKET_SIZE = BLOCK + PACKET_OVERHEAD
DUMP_REQUEST = bytes.fromhex("441004000000000001")

# Fota IDs are vendor IMcuUpdate command identifiers, NOT UDS SIDs.
F_SESSION_DEFAULT = 0
F_SESSION_PROGRAMMING = 1
F_SESSION_EXTENDED = 2
F_ECU_RESET_HARD = 5
F_SA_SEED_L11 = 16
F_SA_KEY_L11 = 17
F_DTC_OFF = 25
F_DTC_ON = 24
F_COMM_OFF = 35
F_COMM_ON = 26
F_READ_DID = 38
F_DOWNLOAD = 40
F_TRANSFER = 41
F_TRANSFER_EXIT = 42
F_ROUTINE_0202 = 43
F_ROUTINE_FF00 = 45
F_ROUTINE_FF01 = 46

ROOT = Path(__file__).resolve().parent
AGENT_PATH = ROOT / "agent" / "ipk_ram_dumper.bin"
BRIDGE_DEX = ROOT / "bridge" / "dex" / "classes.dex"


class IpkError(RuntimeError):
    pass


class TimeoutIpk(IpkError):
    pass


class NegativeResponse(IpkError):
    def __init__(self, sid: int, nrc: int, data: bytes):
        self.sid, self.nrc, self.data = sid, nrc, data
        super().__init__(f"NRC 0x{nrc:02X} for SID 0x{sid:02X}")


@dataclass
class Reply:
    sid: int
    data: bytes


@dataclass
class Frame:
    ecu: int
    service: int
    data: bytes
    raw: bytes


def hex_to_bytes(value: str) -> bytes:
    return bytes.fromhex("".join(value.split()))


def bytes_to_hex(value: bytes) -> str:
    return " ".join(f"{b:02X}" for b in value)


def build_agent(base: bytes, first: int, end: int) -> bytes:
    """Copy the 348-byte PIC agent and patch only its two range literals."""
    if len(base) != AGENT_SIZE or zlib.crc32(base) & 0xFFFFFFFF != AGENT_CRC32:
        raise IpkError("RAM agent is corrupted (size/CRC mismatch)")
    if not (0 <= first < end <= TOTAL_BLOCKS):
        raise IpkError(f"invalid block range {first}..{end - 1}")
    chunk_end = min(end, first + CHUNK_BLOCKS)
    out = bytearray(base)
    out[0xB0:0xB4] = (BASE + first * BLOCK).to_bytes(4, "little")
    out[0xB4:0xB8] = (BASE + chunk_end * BLOCK).to_bytes(4, "little")
    return bytes(out)


def agent_range(agent: bytes) -> tuple[int, int]:
    first = (int.from_bytes(agent[0xB0:0xB4], "little") - BASE) // BLOCK
    end = (int.from_bytes(agent[0xB4:0xB8], "little") - BASE) // BLOCK
    return first, end


def security_key_flash(seed: bytes, secret: bytes = b"\x31\x23\x56\x71") -> bytes:
    """Level-11 key transformation used by this IPK family. Research use only."""
    if len(seed) != 4 or len(secret) != 4:
        raise IpkError("seed and secret must be four bytes")
    x = [seed[i] ^ secret[i] for i in range(4)]
    return bytes([
        ((x[2] << 6) & 0xC0) | ((x[3] >> 2) & 0x3F),
        (x[0] & 0x3F) | ((x[3] << 6) & 0xC0),
        (x[0] & 0xFC) | ((x[1] >> 6) & 0x03),
        (x[1] & 0xFC) | (x[2] & 0x03),
    ])


class RxParser:
    """Reassemble VHAL events, including the gateway's 1016+16-byte quirk."""

    def __init__(self):
        self.multi: dict[int, tuple[int, list[bytes]]] = {}
        self.pending: Optional[bytes] = None
        self.pending_ecu = 0

    def clear(self):
        self.multi.clear()
        self.pending = None
        self.pending_ecu = 0

    def feed(self, raw: bytes) -> Optional[Frame]:
        if len(raw) < 8:
            return None
        response_low, index, total = raw[4], raw[5], raw[6]
        ecu = 0x700 + response_low - 8
        payload = raw[7:]
        if not payload:
            return None
        if total <= 1:
            self.multi.pop(ecu, None)
            frame = Frame(ecu, payload[0], payload, raw)
            return self._finish(frame)
        if not 1 <= index <= total:
            self.multi.pop(ecu, None)
            return None
        if index == 1:
            entry = (total, [])
            self.multi[ecu] = entry
        else:
            entry = self.multi.get(ecu)
            if entry is None:
                return None
        expected_total, parts = entry
        if expected_total != total or index != len(parts) + 1:
            self.multi.pop(ecu, None)
            return None
        parts.append(payload)
        if index < total:
            return None
        self.multi.pop(ecu, None)
        data = b"".join(parts)
        return self._finish(Frame(ecu, data[0], data, raw))

    def _finish(self, frame: Frame) -> Optional[Frame]:
        pending = self.pending
        if pending is not None:
            if frame.ecu != self.pending_ecu:
                return frame
            combined = pending + frame.data
            if len(combined) == PACKET_SIZE:
                self.pending = None
                self.pending_ecu = 0
                return Frame(frame.ecu, PACKET_SID, combined, frame.raw)
            if len(combined) < PACKET_SIZE:
                self.pending = combined
                return None
            self.pending = None
        if frame.service == PACKET_SID and 1 <= len(frame.data) < PACKET_SIZE:
            self.pending = frame.data
            self.pending_ecu = frame.ecu
            return None
        return frame


class DumpImage:
    def __init__(self):
        self.image = bytearray(b"\xff" * SIZE)
        self.have = bytearray(TOTAL_BLOCKS)
        self.accepted = 0
        self.duplicates = 0
        self.rejected = 0

    @property
    def missing_count(self):
        return TOTAL_BLOCKS - self.accepted

    def offer(self, data: bytes) -> bool:
        if len(data) != PACKET_SIZE:
            self.rejected += 1
            return False
        magic = int.from_bytes(data[:4], "little")
        address = int.from_bytes(data[4:8], "little")
        offset = address - BASE
        if magic != PACKET_MAGIC or offset < 0 or offset % BLOCK or offset >= SIZE:
            self.rejected += 1
            return False
        block = offset // BLOCK
        if self.have[block]:
            self.duplicates += 1
            return False
        self.have[block] = 1
        self.image[block * BLOCK:(block + 1) * BLOCK] = data[PACKET_OVERHEAD:]
        self.accepted += 1
        return True

    def missing_ranges(self) -> list[tuple[int, int]]:
        out, start = [], None
        for block, have in enumerate(self.have):
            if not have and start is None:
                start = block
            elif have and start is not None:
                out.append((start, block - 1))
                start = None
        if start is not None:
            out.append((start, TOTAL_BLOCKS - 1))
        return out

    def header8(self) -> Optional[bytes]:
        if not self.have[APP_HEADER_BLOCK]:
            return None
        return bytes(self.image[APP_HEADER_ADDRESS - BASE:APP_HEADER_ADDRESS - BASE + 8])


class AdbBridgeTransport:
    """PC-side transport: adb -> app_process bridge -> vendor HIDLUDS gateway."""

    def __init__(self, adb: str, serial: str, log: Callable[[str], None] = lambda _: None):
        self.adb, self.serial, self.log = adb, serial, log
        self.proc = None
        self.events: queue.Queue = queue.Queue()
        self.rx_parser = RxParser()
        self.rx_buffer: list[bytes] = []
        self.next_id = 1
        self.ready = False
        self.stderr_lines: list[str] = []
        self.remote_dir = "/data/local/tmp/sx11_ipk_bridge"

    def _adb(self, *args: str, check=True, timeout=20) -> subprocess.CompletedProcess:
        cmd = [self.adb, "-s", self.serial, *args]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        if check and result.returncode != 0:
            raise IpkError(f"adb {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
        return result

    def connect(self):
        state = self._adb("get-state").stdout.decode().strip()
        if state != "device":
            raise IpkError(f"ADB device is not ready: {state!r}")
        for local in (BRIDGE_DEX, AGENT_PATH):
            if not local.is_file():
                raise IpkError(f"missing local runtime file: {local}")
        self._adb("shell", "mkdir", "-p", self.remote_dir)
        remote_dex = self.remote_dir + "/bridge.dex"
        self._adb("push", str(BRIDGE_DEX), remote_dex, timeout=30)
        command = f"CLASSPATH={remote_dex} app_process /system/bin dev.sx11lab.bridge.Sx11Bridge"
        self.proc = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=1, text=True, encoding="utf-8", errors="replace",
        )
        atexit.register(self.close)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            event = self._event(deadline - time.monotonic())
            if event.get("event") == "ready" and event.get("hal") and event.get("car"):
                self.ready = True
                return
            if event.get("event") == "error":
                raise IpkError("bridge init failed: " + event.get("message", "unknown"))
        raise TimeoutIpk("head-unit bridge did not become ready: " + " | ".join(self.stderr_lines[-3:]))

    def _read_stdout(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line.startswith("@@SX11@@"):
                continue
            try:
                self.events.put(json.loads(line[8:]))
            except json.JSONDecodeError:
                pass

    def _read_stderr(self):
        for line in self.proc.stderr:
            if line.strip():
                self.stderr_lines.append(line.strip())
                if len(self.stderr_lines) > 20:
                    self.stderr_lines.pop(0)

    def _event(self, timeout: float) -> dict:
        try:
            return self.events.get(timeout=max(0.001, timeout))
        except queue.Empty:
            raise TimeoutIpk("timeout waiting for head-unit bridge event")

    def _request(self, payload: dict, timeout: float) -> dict:
        if self.proc is None:
            raise IpkError("bridge is not connected")
        payload = dict(payload, id=self.next_id)
        self.next_id = (self.next_id % 1_000_000) + 1
        self.proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
        self.proc.stdin.flush()
        return payload["id"]

    def speed_kmh(self) -> float:
        cmd_id = self._request({"cmd": "speed"}, 3)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            event = self._event(deadline - time.monotonic())
            if event.get("id") == cmd_id:
                if event.get("event") == "speed":
                    return float(event["kmh"])
                raise IpkError("speed query failed: " + event.get("message", "unknown"))
        raise TimeoutIpk("speed query timed out")

    def send(self, fota_id: int, request_sid: int, payload: bytes = b"", *,
             broadcast: bool = False, frame_timeout: float = 5.0,
             overall_timeout: float = 15.0, on_raw: Optional[Callable[[Frame], None]] = None,
             on_pending: Optional[Callable[[], None]] = None) -> Optional[Reply]:
        self.rx_parser.clear()
        self.rx_buffer.clear()
        cmd_id = self._request({"cmd": "send", "ecu": BROADCAST_ID if broadcast else ECU_ID,
                                "fotaId": fota_id, "payload": payload.hex(), "broadcast": broadcast}, 3)
        deadline = time.monotonic() + overall_timeout
        frame_deadline = min(deadline, time.monotonic() + frame_timeout)
        while time.monotonic() < deadline:
            if time.monotonic() >= frame_deadline:
                raise TimeoutIpk(f"no response for SID 0x{request_sid:02X} (fotaId={fota_id})")
            event = self._event(min(frame_deadline, deadline) - time.monotonic())
            kind = event.get("event")
            if kind == "error" and event.get("id") == cmd_id:
                raise IpkError(f"bridge send failed: {event.get('message')}")
            if kind == "ack" and event.get("id") == cmd_id:
                if broadcast:
                    return None
                continue
            if kind != "rx":
                continue
            frame = self.rx_parser.feed(bytes.fromhex(event.get("hex", "")))
            if frame is None:
                continue
            frame_deadline = min(deadline, time.monotonic() + frame_timeout)
            if frame.ecu != ECU_ID:
                continue
            if on_raw is not None:
                on_raw(frame)
            if frame.service == PACKET_SID:
                continue  # custom dump frames are not the final UDS reply
            if frame.service == 0x7F and len(frame.data) >= 3:
                rejected, nrc = frame.data[1], frame.data[2]
                if rejected != request_sid:
                    continue
                if nrc == 0x78:
                    if on_pending:
                        on_pending()
                    continue
                raise NegativeResponse(rejected, nrc, frame.data)
            if frame.service == ((request_sid + 0x40) & 0xFF):
                return Reply(frame.service, frame.data)
        raise TimeoutIpk(f"overall timeout for SID 0x{request_sid:02X}")

    def close(self):
        if self.proc is None:
            return
        try:
            if self.proc.poll() is None:
                self._request({"cmd": "quit"}, 1)
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.terminate()
        except Exception:
            pass
        self.proc = None
        self.ready = False
        try:
            self._adb("shell", "rm", "-rf", self.remote_dir, check=False, timeout=10)
        except Exception:
            pass


class Dumper:
    def __init__(self, transport, agent: bytes, log: Callable[[str], None] = print,
                 sleep: Callable[[float], None] = time.sleep, max_passes: int = MAX_READ_PASSES):
        self.t, self.log, self.sleep, self.max_passes = transport, log, sleep, max_passes
        if len(agent) != AGENT_SIZE or zlib.crc32(agent) & 0xFFFFFFFF != AGENT_CRC32:
            raise IpkError("RAM agent corrupted")
        self.agent = agent
        self.image = DumpImage()
        self.app_invalidated = False
        self.pass_count = 0

    def _require(self, reply: Optional[Reply], expected: int, step: str) -> Reply:
        if reply is None or reply.sid != expected:
            got = "none" if reply is None else f"0x{reply.sid:02X}"
            raise IpkError(f"{step}: expected SID 0x{expected:02X}, got {got}")
        return reply

    @staticmethod
    def _routine_ok(reply: Reply, expected_id: int):
        d = reply.data
        if len(d) < 5 or d[0] != 0x71 or d[1] != 0x01 or int.from_bytes(d[2:4], "big") != expected_id or d[4] != 4:
            raise IpkError(f"routine {expected_id:04X} failed: {bytes_to_hex(d)}")

    def probe(self):
        info = {"session": None, "part": None, "sw": None, "boot": None}
        for key, hi, lo in [("session", 0xF1, 0x86), ("part", 0xF1, 0x87),
                            ("sw", 0xF1, 0x89), ("boot", 0xF1, 0x80)]:
            try:
                r = self.t.send(F_READ_DID, 0x22, bytes([hi, lo]), frame_timeout=2, overall_timeout=3)
                if r and r.sid == 0x62 and len(r.data) >= 3:
                    val = r.data[3:]
                    info[key] = val[0] if key == "session" and val else (val.decode("ascii", "replace").strip("\x00 ") if val else None)
            except (NegativeResponse, TimeoutIpk, IpkError):
                pass
        return info

    def precheck(self):
        speed = self.t.speed_kmh()
        if speed > 0.5:
            raise IpkError(f"vehicle is moving ({speed:.1f} km/h); stop first")
        info = self.probe()
        if info["session"] is None:
            try:
                r = self.t.send(F_SESSION_DEFAULT, 0x10, frame_timeout=2.5, overall_timeout=3)
                if r is None:
                    raise IpkError("no default-session reply")
            except Exception as exc:
                raise IpkError("IPK did not respond") from exc
        return info

    def prepare_bus(self, already_fbl=False):
        for fota, sid in [(F_SESSION_EXTENDED, 0x10), (F_DTC_OFF, 0x85), (F_COMM_OFF, 0x28)]:
            try:
                self.t.send(fota, sid, broadcast=True, frame_timeout=0.2, overall_timeout=0.2)
            except Exception:
                pass
            self.sleep(0.05)
            if not already_fbl:
                try:
                    self.t.send(fota, sid, frame_timeout=1.5, overall_timeout=2.5)
                except Exception as exc:
                    self.log(f"note: physical {sid:02X}: {exc}")
            self.sleep(0.05)

    def enter_programming(self):
        for attempt in range(1, 4):
            try:
                r = self.t.send(F_SESSION_PROGRAMMING, 0x10, frame_timeout=5, overall_timeout=15)
                if self._require(r, 0x50, "10 02"):
                    self.log("IPK entered programming session")
                    return
            except Exception as exc:
                self.log(f"10 02 attempt {attempt}: {exc}")
                self.sleep(0.3)
        raise IpkError("could not enter programming session")

    def unlock(self):
        r = self._require(self.t.send(F_SA_SEED_L11, 0x27), 0x67, "27 11")
        seed = r.data[2:6]
        if len(seed) != 4:
            raise IpkError("short seed")
        if any(seed):
            key = security_key_flash(seed)
            self._require(self.t.send(F_SA_KEY_L11, 0x27, key), 0x67, "27 12")
        self.log("security access L11 OK")

    def upload_agent(self, first: int, end: int):
        patched = build_agent(self.agent, first, end)
        payload = b"\x00\x44" + AGENT_ADDRESS.to_bytes(4, "big") + len(patched).to_bytes(4, "big")
        self._require(self.t.send(F_DOWNLOAD, 0x34, payload), 0x74, "34 agent")
        self._require(self.t.send(F_TRANSFER, 0x36, b"\x01" + patched), 0x76, "36 agent")
        self._require(self.t.send(F_TRANSFER_EXIT, 0x37), 0x77, "37 agent")
        crc = (zlib.crc32(patched) & 0xFFFFFFFF).to_bytes(4, "big")
        r = self._require(self.t.send(F_ROUTINE_0202, 0x31, crc, overall_timeout=30), 0x71, "0202 agent")
        self._routine_ok(r, 0x0202)

    def read_window(self, first: int, end: int):
        self.app_invalidated = True
        def raw(frame: Frame):
            if frame.service == PACKET_SID:
                self.image.offer(frame.data)
        r = self.t.send(F_ROUTINE_FF00, 0x31, DUMP_REQUEST, frame_timeout=20,
                        overall_timeout=3600, on_raw=raw)
        if r is None:
            raise IpkError("no FF00 reply")
        self._require(r, 0x71, "FF00")
        self._routine_ok(r, 0xFF00)

    def restore_header(self, header8: bytes):
        if len(header8) != 8:
            raise IpkError("header must be eight bytes")
        payload = b"\x00\x44" + APP_HEADER_ADDRESS.to_bytes(4, "big") + (8).to_bytes(4, "big")
        self._require(self.t.send(F_DOWNLOAD, 0x34, payload), 0x74, "34 restore")
        self._require(self.t.send(F_TRANSFER, 0x36, b"\x01" + header8), 0x76, "36 restore")
        self._require(self.t.send(F_TRANSFER_EXIT, 0x37), 0x77, "37 restore")
        crc = (zlib.crc32(header8) & 0xFFFFFFFF).to_bytes(4, "big")
        r = self._require(self.t.send(F_ROUTINE_0202, 0x31, crc, frame_timeout=6, overall_timeout=60),
                          0x71, "0202 restore")
        self._routine_ok(r, 0x0202)
        r = self._require(self.t.send(F_ROUTINE_FF01, 0x31, frame_timeout=6, overall_timeout=60),
                          0x71, "FF01 restore")
        self._routine_ok(r, 0xFF01)
        self.log("application-valid flag restored")

    def reset_and_verify(self):
        try:
            self.t.send(F_ECU_RESET_HARD, 0x11, frame_timeout=2.5, overall_timeout=4)
        except Exception:
            pass
        self.sleep(2.0)
        for fota, sid in [(F_SESSION_EXTENDED, 0x10), (F_COMM_ON, 0x28), (F_DTC_ON, 0x85), (F_SESSION_DEFAULT, 0x10)]:
            try:
                self.t.send(fota, sid, broadcast=True, frame_timeout=0.2, overall_timeout=0.2)
            except Exception:
                pass
            self.sleep(0.05)
        self.sleep(1.0)
        info = self.probe()
        return info

    def run(self, pre_info=None):
        failure = None
        passes = 0
        try:
            info = pre_info or self.precheck()
            self.prepare_bus(info.get("session") == 2)
            self.enter_programming()
            self.unlock()
            cursor = 0
            progressed = False
            while True:
                ranges = self.image.missing_ranges()
                if not ranges or passes >= self.max_passes:
                    break
                candidate = next((max(start, cursor) for start, end in ranges if end >= cursor), None)
                wrapped = candidate is None
                if wrapped:
                    if passes > 0 and not progressed:
                        break
                    progressed = False
                start = candidate if candidate is not None else ranges[0][0]
                end = min(TOTAL_BLOCKS, start + CHUNK_BLOCKS)
                passes += 1
                before = self.image.accepted
                self.log(f"pass {passes}: blocks {start}..{end-1} ({self.image.missing_count} missing)")
                self.upload_agent(start, end)
                self.read_window(start, end)
                gained = self.image.accepted - before
                self.log(f"pass {passes}: +{gained}, total {self.image.accepted}/{TOTAL_BLOCKS}, duplicates={self.image.duplicates}, rejected={self.image.rejected}")
                if self.image.missing_count == 0 or passes >= self.max_passes:
                    break
                if gained:
                    progressed = True
                cursor = start if gained else end
            self.pass_count = passes
        except Exception as exc:
            failure = exc
            self.pass_count = passes
        recovery_error = None
        recovery_ok = True
        if self.app_invalidated:
            try:
                header = self.image.header8()
                if header is None:
                    # Ask the agent for just the header block before recovery.
                    before = self.image.accepted
                    self.upload_agent(APP_HEADER_BLOCK, APP_HEADER_BLOCK + 1)
                    self.read_window(APP_HEADER_BLOCK, APP_HEADER_BLOCK + 1)
                    self.log(f"recovery header pass: +{self.image.accepted - before}")
                    header = self.image.header8()
                if header is None:
                    raise IpkError("application header unavailable: cannot restore boot flag")
                self.restore_header(header)
            except Exception as exc:
                recovery_error = exc
                recovery_ok = False
        post = None
        if self.app_invalidated and recovery_ok:
            post = self.reset_and_verify()
        elif not self.app_invalidated:
            # No destructive routine was started. Still undo any broadcast
            # communication-control changes on a best-effort basis.
            try:
                for fota, sid in [(F_SESSION_EXTENDED, 0x10), (F_COMM_ON, 0x28),
                                  (F_DTC_ON, 0x85), (F_SESSION_DEFAULT, 0x10)]:
                    self.t.send(fota, sid, broadcast=True, frame_timeout=0.2, overall_timeout=0.2)
                    self.sleep(0.05)
            except Exception:
                pass
        return {"complete": self.image.missing_count == 0, "failure": failure,
                "recovery_error": recovery_error, "post": post, "passes": self.pass_count}


def verify_image(data: bytes) -> list[str]:
    problems = []
    if len(data) != SIZE:
        problems.append(f"size {len(data)} != {SIZE}")
        return problems
    magic, length, stored = (int.from_bytes(data[0x40000 + i:0x40004 + i], "little") for i in (0, 4, 8))
    if magic != 0x55555555:
        problems.append(f"bad magic 0x{magic:08X}")
    if length != 0xBFF00:
        problems.append(f"unexpected CRC length 0x{length:X}")
    if length <= SIZE - 0x40100 and (zlib.crc32(data[0x40100:0x40100 + length]) & 0xFFFFFFFF) != stored:
        problems.append("application CRC mismatch")
    for off in (0, 0x40100, 0x80000):
        sp, reset = (int.from_bytes(data[off + i:off + i + 4], "little") for i in (0, 4))
        if not (0x28000000 <= sp <= 0x28060000) or not (reset & 1) or not (BASE <= reset < BASE + SIZE):
            problems.append(f"implausible vector pair at 0x{BASE + off:X}")
    boot = hashlib.sha256(data[:0x40000]).hexdigest()
    if boot != "84640eb3f849eba5ffd88b1a139b929ec29b3239342f096f100392aa502e2fe7":
        problems.append("boot region hash differs from reference")
    return problems


def atomic_write(path: Path, data: bytes):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_result(out: Path, dumper: Dumper, meta: dict):
    image = bytes(dumper.image.image)
    report = {
        "kind": "full" if dumper.image.missing_count == 0 else "partial",
        "bytes": len(image), "receivedBlocks": dumper.image.accepted,
        "totalBlocks": TOTAL_BLOCKS, "sha256": hashlib.sha256(image).hexdigest(),
        "missingRanges": [f"{a}-{b}" for a, b in dumper.image.missing_ranges()],
        "bootFlagRestored": (not dumper.app_invalidated) or meta.get("recovery_error") is None,
        "startupConfirmed": bool(meta.get("post") and meta["post"].get("session") == 1),
    }
    report.update({k: v for k, v in meta.items() if k in ("failure", "recovery_error")})
    if report["failure"] is not None:
        report["failure"] = str(report["failure"])
    if report["recovery_error"] is not None:
        report["recovery_error"] = str(report["recovery_error"])
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, image)
    atomic_write(out.with_suffix(out.suffix + ".json"), json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
    return report


def load_agent() -> bytes:
    return AGENT_PATH.read_bytes()


def cmd_verify(args):
    problems = verify_image(Path(args.file).read_bytes())
    for line in problems:
        print("FAIL:", line)
    if problems:
        return 1
    print("OK: image structure, CRC, vectors and boot-region hash are valid")
    return 0


def cmd_dump(args):
    if args.allow_write:
        raise SystemExit("This tool never writes firmware. Remove --allow-write.")
    agent = load_agent()
    transport = AdbBridgeTransport(args.adb, args.serial, log=print)
    try:
        transport.connect()
        dumper = Dumper(transport, agent, log=print)
        original_save = dumper.upload_agent
        # Persist the last known application header after each pass, so a
        # failed run has rollback material on disk even if Python is killed.
        def save_journal():
            if args.work:
                work = Path(args.work)
                work.mkdir(parents=True, exist_ok=True)
                atomic_write(work / "image.part", bytes(dumper.image.image))
                h = dumper.image.header8()
                if h is not None:
                    atomic_write(work / "app_header8.bin", h)
        orig_read = dumper.read_window
        def wrapped_read(first, end):
            orig_read(first, end)
            save_journal()
        dumper.read_window = wrapped_read
        info = dumper.precheck()
        print("Precheck:", {k: v for k, v in info.items() if k not in ("vin",)})
        if args.dry_run:
            print("DRY RUN: transport and IPK responded; no RAM upload or FF00 was performed.")
            return 0
        result = dumper.run(info)
        report = save_result(Path(args.output), dumper, result)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["kind"] == "full" and report["bootFlagRestored"] and report["startupConfirmed"] else 2
    finally:
        transport.close()


def cmd_recover(args):
    """Recover a cluster left in the loader using a previously saved header8."""
    header_path = Path(args.header)
    if not header_path.is_file():
        raise SystemExit(f"no saved header: {header_path}; cannot recover safely")
    header = header_path.read_bytes()
    if len(header) != 8:
        raise SystemExit("header must be exactly 8 bytes")
    transport = AdbBridgeTransport(args.adb, args.serial, log=print)
    try:
        transport.connect()
        dumper = Dumper(transport, load_agent(), log=print)
        info = dumper.probe()
        if info.get("session") is None:
            raise IpkError("IPK is not answering; recovery not attempted")
        dumper.prepare_bus(info.get("session") == 2)
        dumper.enter_programming()
        dumper.unlock()
        dumper.restore_header(header)
        post = dumper.reset_and_verify()
        print("Recovery post-check:", post)
        return 0 if post.get("session") == 1 else 2
    finally:
        transport.close()


def cmd_demo(args):
    print("Use: python -m unittest discover -s tests -v   (see README_RU.md)")
    return 0


def main():
    parser = argparse.ArgumentParser(description="SX11 IPK Lab Python dumper")
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"), help="path to adb executable")
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL", ""), help="ADB serial / host:port")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("verify", help="offline verify a saved 0x410000 image")
    p.add_argument("file")
    p.set_defaults(func=cmd_verify)
    p = sub.add_parser("dump", help="read Code Flash using Python + temporary DEX bridge")
    p.add_argument("--output", default="ipk_full.bin")
    p.add_argument("--work", default="sx11-work", help="rollback journal directory")
    p.add_argument("--dry-run", action="store_true", help="connect and probe only; no destructive step")
    p.add_argument("--allow-write", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("recover", help="restore application-valid flag from saved 8 header bytes")
    p.add_argument("--header", default="sx11-work/app_header8.bin")
    p.set_defaults(func=cmd_recover)
    sub.add_parser("demo", help="offline demo instructions").set_defaults(func=cmd_demo)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
