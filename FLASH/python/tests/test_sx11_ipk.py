"""Offline tests for the Python dumper. No hardware or network is used."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sx11_ipk as ipk


class FakeTransport:
    """Protocol-level IPK simulator with packet loss and rollback tracking."""
    def __init__(self):
        # Synthetic image; first 8 bytes intentionally arbitrary real-looking header.
        self.flash = bytearray((i * 31 + 7) & 0xFF for i in range(ipk.SIZE))
        self.flash[0x40000:0x40008] = bytes.fromhex("5555555500ff0b00")
        self.session = 1
        self.unlocked = False
        self.agent = None
        self.agent_crc_ok = False
        self.download_target = None
        self.download = None
        self.restore_header = None
        self.app_valid = True
        self.ff00_calls = 0
        self.dropped = []
        self.on_first_ff00 = None
        self.loss = lambda block: False

    def connect(self):
        return None

    def close(self):
        return None

    def speed_kmh(self):
        return 0.0

    def _positive(self, sid, tail=b""):
        return ipk.Reply(sid, bytes([sid]) + tail)

    def _generic(self, sid, fota):
        if sid == 0x10:
            new = {ipk.F_SESSION_DEFAULT: 1, ipk.F_SESSION_PROGRAMMING: 2,
                   ipk.F_SESSION_EXTENDED: 3}.get(fota, self.session)
            if fota in (ipk.F_SESSION_DEFAULT, ipk.F_SESSION_EXTENDED):
                self.session = new
            elif fota == ipk.F_SESSION_PROGRAMMING:
                self.session = 2
            return self._positive(0x50, bytes([self.session]))
        if sid == 0x85:
            return self._positive(0xC5, bytes([fota - ipk.F_DTC_ON + 1]))
        if sid == 0x28:
            return self._positive(0x68, bytes([0]))
        return None

    def send(self, fota, sid, payload=b"", **kw):
        broadcast = kw.get("broadcast", False)
        on_raw = kw.get("on_raw")
        if broadcast:
            self._generic(sid, fota)
            return None
        if sid == 0x22:
            did = payload[-2:]
            value = {bytes([0xF1, 0x86]): bytes([1]), bytes([0xF1, 0x87]): b"8892922938",
                     bytes([0xF1, 0x89]): b"0007211C20/AA", bytes([0xF1, 0x80]): b"V1.8"}.get(did)
            if value is None:
                raise ipk.NegativeResponse(sid, 0x31, b"\x7f\x22\x31")
            return self._positive(0x62, did + value)
        if sid == 0x10:
            return self._generic(sid, fota)
        if sid == 0x27:
            if fota == ipk.F_SA_SEED_L11:
                self.unlocked = False
                return self._positive(0x67, b"\x11\x12\x34\x56\x78")
            if fota == ipk.F_SA_KEY_L11:
                if payload != ipk.security_key_flash(bytes.fromhex("12345678")):
                    raise ipk.NegativeResponse(sid, 0x35, b"\x7f\x27\x35")
                self.unlocked = True
                return self._positive(0x67, b"\x12")
        if sid == 0x34:
            self.download_target = int.from_bytes(payload[2:6], "big")
            self.download = bytearray()
            return self._positive(0x74)
        if sid == 0x36:
            self.download.extend(payload[1:])
            return self._positive(0x76)
        if sid == 0x37:
            if self.download_target == ipk.AGENT_ADDRESS:
                self.agent = bytes(self.download)
                self.agent_crc_ok = False
            elif self.download_target == ipk.APP_HEADER_ADDRESS:
                self.restore_header = bytes(self.download)
            return self._positive(0x77)
        if sid == 0x31 and fota == ipk.F_ROUTINE_0202:
            expected = zlib.crc32(self.download or b"") & 0xFFFFFFFF
            got = int.from_bytes(payload[:4], "big")
            ok = got == expected
            if self.download_target == ipk.AGENT_ADDRESS and ok:
                self.agent_crc_ok = True
            return self._positive(0x71, b"\x01\x02\x02" + bytes([4 if ok else 5]))
        if sid == 0x31 and fota == ipk.F_ROUTINE_FF01:
            ok = self.restore_header == bytes(self.flash[0x40000:0x40008])
            if ok:
                self.app_valid = True
            return self._positive(0x71, b"\x01\xff\x01" + bytes([4 if ok else 5]))
        if sid == 0x31 and fota == ipk.F_ROUTINE_FF00:
            self.ff00_calls += 1
            self.app_valid = False
            if self.on_first_ff00 is not None and self.ff00_calls == 1:
                hook, self.on_first_ff00 = self.on_first_ff00, None
                hook(self)
                raise ipk.TimeoutIpk("simulated FF00 failure")
            if not self.unlocked or self.agent is None or not self.agent_crc_ok:
                raise ipk.IpkError("agent is not ready")
            start, end = ipk.agent_range(self.agent)
            for block in range(start, end):
                if self.loss(block):
                    self.dropped.append(block)
                    continue
                packet = (struct.pack("<II", ipk.PACKET_MAGIC, ipk.BASE + block * ipk.BLOCK)
                          + bytes(self.flash[block * ipk.BLOCK:(block + 1) * ipk.BLOCK]))
                if on_raw:
                    on_raw(ipk.Frame(ipk.ECU_ID, ipk.PACKET_SID, packet, packet))
            return self._positive(0x71, b"\x01\xff\x00\x04")
        if sid == 0x11:
            if not self.app_valid:
                raise ipk.TimeoutIpk("no reboot without restored app flag")
            self.session = 1
            self.unlocked = False
            return self._positive(0x51, b"\x01")
        raise ipk.IpkError(f"fake transport: unsupported SID {sid:02X} fota {fota}")

import struct


@unittest.skipUnless((ROOT / "agent" / "ipk_ram_dumper.bin").is_file(), "agent asset missing")
class CoreTests(unittest.TestCase):
    def setUp(self):
        self.agent = ipk.load_agent()

    def test_agent_identity_and_crc(self):
        self.assertEqual(len(self.agent), 348)
        self.assertEqual(zlib.crc32(self.agent) & 0xFFFFFFFF, 0xF9E7ACE4)
        self.assertEqual(hashlib.sha256(self.agent).hexdigest(),
                         "5f062ca66d15fd5387e3ef27fb930f9f2316e48e6a6a2fa350dee28edb166bf5")

    def test_agent_patch_caps_to_48_blocks(self):
        p = ipk.build_agent(self.agent, 100, 257)
        self.assertEqual(ipk.agent_range(p), (100, 148))
        self.assertEqual([i for i in range(len(p)) if p[i] != self.agent[i]], [0xB1, 0xB2, 0xB5, 0xB6])
        whole = ipk.build_agent(self.agent, 0, ipk.TOTAL_BLOCKS)
        self.assertEqual(ipk.agent_range(whole), (0, 48))
        with self.assertRaises(ipk.IpkError):
            ipk.build_agent(self.agent, 5, 5)
        with self.assertRaises(ipk.IpkError):
            ipk.build_agent(self.agent, 0, ipk.TOTAL_BLOCKS + 1)

    def test_security_vector(self):
        self.assertEqual(ipk.security_key_flash(bytes.fromhex("12345678")), bytes.fromhex("02632014"))
        self.assertEqual(ipk.security_key_flash(b"\x31\x23\x56\x71"), b"\0\0\0\0")

    def test_rx_gateway_1016_plus_16(self):
        p = ipk.RxParser()
        header = bytes(4) + bytes([0x29, 1, 1])
        first = bytes([0xE0]) + bytes(1015)
        second = bytes([0xAA]) + bytes(15)
        self.assertIsNone(p.feed(header + first))
        frame = p.feed(header + second)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.service, 0xE0)
        self.assertEqual(len(frame.data), 1032)
        self.assertEqual(frame.ecu, 0x721)

    def test_rx_multiframe_and_clear(self):
        p = ipk.RxParser()
        raw = bytes(4) + bytes([0x29, 1, 2]) + b"\x62\xf1\x86\x01\x02"
        self.assertIsNone(p.feed(raw))
        raw2 = bytes(4) + bytes([0x29, 2, 2]) + b"\x03\x04"
        frame = p.feed(raw2)
        self.assertEqual(frame.service, 0x62)
        self.assertEqual(frame.data, b"\x62\xf1\x86\x01\x02\x03\x04")
        p.clear()
        self.assertIsNone(p.pending)

    def test_image_assembler_validation_and_gaps(self):
        img = ipk.DumpImage()
        def packet(block, magic=ipk.PACKET_MAGIC):
            return struct.pack("<II", magic, ipk.BASE + block * ipk.BLOCK) + bytes([block % 251]) * ipk.BLOCK
        self.assertTrue(img.offer(packet(0)))
        self.assertFalse(img.offer(packet(0)))
        self.assertEqual(img.duplicates, 1)
        self.assertFalse(img.offer(packet(1, 0x12345678)))
        self.assertEqual(img.rejected, 1)
        self.assertEqual(img.missing_ranges(), [(1, ipk.TOTAL_BLOCKS - 1)])
        self.assertEqual(len(img.image), ipk.SIZE)

    def test_verify_rejects_wrong_size_and_magic(self):
        self.assertTrue(ipk.verify_image(b"\0" * 10))
        bad = bytearray(ipk.SIZE)
        self.assertTrue(ipk.verify_image(bytes(bad)))


class DumperTests(unittest.TestCase):
    def setUp(self):
        self.agent = ipk.load_agent()

    def new_dumper(self, fake, max_passes=1000):
        return ipk.Dumper(fake, self.agent, log=lambda _: None, sleep=lambda _: None, max_passes=max_passes)

    def test_full_dump_87_passes_and_rollback(self):
        fake = FakeTransport()
        d = self.new_dumper(fake)
        info = d.precheck()
        self.assertEqual(info["session"], 1)
        r = d.run(info)
        self.assertTrue(r["complete"], r)
        self.assertIsNone(r["failure"])
        self.assertIsNone(r["recovery_error"])
        self.assertEqual(r["passes"], 87)
        self.assertEqual(bytes(d.image.image), bytes(fake.flash))
        self.assertTrue(fake.app_valid)
        self.assertEqual(r["post"]["session"], 1)

    def test_transient_loss_is_repaired(self):
        fake = FakeTransport()
        lost = {5, 100, 2000, 4159}
        def loss(block):
            if block in lost:
                lost.remove(block)
                return True
            return False
        fake.loss = loss
        d = self.new_dumper(fake)
        r = d.run(d.precheck())
        self.assertTrue(r["complete"])
        self.assertGreater(r["passes"], 87)
        self.assertEqual(bytes(d.image.image), bytes(fake.flash))
        self.assertTrue(fake.app_valid)

    def test_persistent_loss_is_reported_and_recovered(self):
        fake = FakeTransport()
        fake.loss = lambda b: b in (5, 3000)
        d = self.new_dumper(fake, max_passes=500)
        r = d.run(d.precheck())
        self.assertFalse(r["complete"])
        self.assertIsNone(r["failure"])
        self.assertEqual(d.image.missing_ranges(), [(5, 5), (3000, 3000)])
        self.assertTrue(fake.app_valid)
        self.assertEqual(r["post"]["session"], 1)

    def test_failed_read_rolls_back_boot_flag(self):
        fake = FakeTransport()
        def fail(_): fake.app_valid = False
        fake.on_first_ff00 = fail
        d = self.new_dumper(fake)
        r = d.run(d.precheck())
        self.assertFalse(r["complete"])
        self.assertIsInstance(r["failure"], ipk.TimeoutIpk)
        self.assertIsNone(r["recovery_error"])
        self.assertTrue(fake.app_valid)
        self.assertEqual(r["post"]["session"], 1)

    def test_save_result_is_atomic_and_reports_state(self):
        fake = FakeTransport()
        fake.loss = lambda b: b == 5
        d = self.new_dumper(fake, max_passes=200)
        r = d.run(d.precheck())
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "dump.bin"
            report = ipk.save_result(out, d, r)
            self.assertTrue(out.is_file())
            self.assertTrue(out.with_suffix(".bin.json").is_file())
            self.assertEqual(len(out.read_bytes()), ipk.SIZE)
            self.assertEqual(report["kind"], "partial")
            # The read was incomplete, yet rollback restored the app and the
            # cluster rebooted into the normal session: these are independent.
            self.assertTrue(report["startupConfirmed"])
            self.assertTrue(report["bootFlagRestored"])
            saved = json.loads(out.with_suffix(".bin.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["receivedBlocks"], ipk.TOTAL_BLOCKS - 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
