"""Vòng 235 — modal quét/hình trực tiếp: JPEG có ảnh thu nhỏ EXIF
không bị cắt ở EOI của thumbnail; snapshot PNG được nhận và gửi
đúng Content-Type."""
from __future__ import annotations

import unittest

from app import lan_device


def jpeg_with_thumbnail() -> bytes:
    thumb = b"\xff\xd8" + b"\x00" * 20 + b"\xff\xd9"
    app1_payload = b"Exif\x00\x00" + thumb
    app1 = b"\xff\xe1" + (len(app1_payload) + 2).to_bytes(2, "big") + app1_payload
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    sos = b"\xff\xda" + (len(sos_payload) + 2).to_bytes(2, "big") + sos_payload
    entropy = b"\x11\x22\xff\x00\x33\xff\xd0\x44"
    return b"\xff\xd8" + app1 + sos + entropy + b"\xff\xd9"


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000a49444154789c63000100000500010d0a2db400000000"
    "49454e44ae426082")


class Audit235LiveFrameTest(unittest.TestCase):
    def test_extract_jpeg_skips_exif_thumbnail(self):
        frame = jpeg_with_thumbnail()
        self.assertEqual(lan_device._extract_jpeg(b"--boundary\r\n" + frame
                                                 + b"\r\n--boundary"),
                         frame)

    def test_extract_jpeg_truncated_returns_none(self):
        frame = jpeg_with_thumbnail()
        self.assertIsNone(lan_device._extract_jpeg(frame[:-10]))

    def test_png_snapshot_recognised(self):
        self.assertEqual(lan_device._extract_image(PNG_1PX), PNG_1PX)
        self.assertIsNone(lan_device._extract_image(PNG_1PX[:-5]))


if __name__ == "__main__":
    unittest.main()
