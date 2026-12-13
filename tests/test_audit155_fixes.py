"""Vòng rà soát 155 — hội viên/hồ sơ sâu lần chín (22/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- FE1 Khóa payload biến thể ở đường hội viên bị bỏ qua lặng lẽ:
  tạo hội viên bằng fullName/phoneNumber/birthDate/emailAddress/
  trialDays/isLocked/faceCode/avatarPath/code báo thiếu họ tên/SĐT;
  sửa hội viên bằng fullName + expectedVersion 999999 không đổi tên,
  không báo lỗi version mà version vẫn tăng (lách khóa lạc quan);
  nhập chỉ số bằng weightKg/heightCm/bodyFatPercent/measuredOn báo
  thiếu chỉ số.
- FE2 Đường tập thử trên server chỉ đọc khóa `days`: gửi
  trial_days/trialDays 7 ngày thì hội viên chỉ được tập thử 1 ngày
  lặng lẽ.
- FE3 Ngày sinh đời cũ ở tương lai làm hội viên không sửa được: form
  gửi lại đúng ngày sinh đã lưu thì validate_birth_date chặn; ngày
  sinh dạng tên tháng ("15 Dec 2030") ô date trống nên lưu là xóa
  ngày sinh (JS legacyDateText không đọc tên tháng).
"""
from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from app import server as server_module
from app import services
from app.db import connect, init_db

TODAY = date.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit155.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member155 {self.seq}",
            "phone": f"090000155{self.seq}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)


class MemberPayloadVariantTest(_Base):
    def test_create_member_camel_keys(self):
        member = services.create_member(self.conn, {
            "fullName": "Nguyen Van Camel",
            "phoneNumber": "0901111551",
            "birthDate": "1990-05-06",
            "emailAddress": "camel@example.vn",
            "gender": "Nam",
            "address": "12 Duong A",
            "note": "ghi chu camel",
            "code": "HV-1551",
            "faceCode": "FACE1551",
            "trialDays": 5,
            "isLocked": False,
        })
        self.assertEqual(member["full_name"], "Nguyen Van Camel")
        self.assertEqual(member["phone"], "0901111551")
        self.assertEqual(member["birth_date"], "1990-05-06")
        self.assertEqual(member["email"], "camel@example.vn")
        self.assertEqual(member["code"], "HV-1551")
        self.assertEqual(
            member["trial_until"], (TODAY + timedelta(days=4)).isoformat())
        self.assertEqual(member["is_locked"], 0)
        rows = self.conn.execute(
            "SELECT external_member_id FROM member_face_enrollments"
            " WHERE member_id = ?", (member["id"],)).fetchall()
        self.assertEqual(
            [row["external_member_id"] for row in rows], ["FACE1551"])

    def test_create_member_snake_key_wins_over_camel_alias(self):
        member = services.create_member(self.conn, {
            "full_name": "Ten That",
            "fullName": "Ten Camel",
            "phone": "0901111552",
            "phoneNumber": "0902222552",
        })
        self.assertEqual(member["full_name"], "Ten That")
        self.assertEqual(member["phone"], "0901111552")

    def test_update_member_camel_keys_and_version(self):
        member = self.member()
        version = member["version"]
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {
                "fullName": "Doi Ten Camel",
                "expectedVersion": 999999,
            })
        unchanged = services.get_member(self.conn, member["id"])
        self.assertEqual(unchanged["full_name"], member["full_name"])
        self.assertEqual(unchanged["version"], version)
        updated = services.update_member(self.conn, member["id"], {
            "fullName": "Doi Ten Camel",
            "phoneNumber": "0901111553",
            "expectedVersion": version,
        })
        self.assertEqual(updated["full_name"], "Doi Ten Camel")
        self.assertEqual(updated["phone"], "0901111553")

    def test_add_measurement_camel_keys(self):
        member = self.member()
        created = services.add_measurement(self.conn, member["id"], {
            "weightKg": "70,5",
            "heightCm": 172,
            "bodyFatPercent": 18.5,
            "measuredOn": "09/12/2026",
            "note": "do camel",
        })
        rows = services.list_measurements(self.conn, member["id"])
        self.assertEqual(len(rows), 1)
        result = rows[0]
        self.assertEqual(created["id"], result["id"])
        self.assertEqual(result["weight_kg"], 70.5)
        self.assertEqual(result["height_cm"], 172.0)
        self.assertEqual(result["body_fat_percent"], 18.5)
        self.assertEqual(result["measured_on"], "2026-12-09")


class LegacyBirthDateTest(_Base):
    def _member_with_future_birth(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET birth_date = ? WHERE id = ?",
            ("2030-01-01", member["id"]))
        self.conn.commit()
        return member

    def test_update_keeps_same_legacy_future_birth_date(self):
        member = self._member_with_future_birth()
        updated = services.update_member(self.conn, member["id"], {
            "full_name": "Doi Ten Giu Ngay Sinh",
            "birth_date": "2030-01-01",
            "expected_version": member["version"],
        })
        self.assertEqual(updated["full_name"], "Doi Ten Giu Ngay Sinh")
        self.assertEqual(updated["birth_date"], "2030-01-01")

    def test_update_keeps_same_legacy_future_birth_date_month_name(self):
        member = self._member_with_future_birth()
        updated = services.update_member(self.conn, member["id"], {
            "full_name": "Doi Ten Giu Ngay Sinh",
            "birthDate": "01 Jan 2030",
            "expectedVersion": member["version"],
        })
        self.assertEqual(updated["full_name"], "Doi Ten Giu Ngay Sinh")
        self.assertEqual(updated["birth_date"], "2030-01-01")

    def test_update_new_future_birth_date_still_rejected(self):
        member = self._member_with_future_birth()
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {
                "birth_date": "2031-06-01",
            })


class TrialDaysVariantHttpTest(_Base):
    def setUp(self):
        super().setUp()
        self.conn.close()
        self.conn = connect(self.db_path)
        self.env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        self.env.start()
        self.httpd = server_module.ThreadingHTTPServer(
            ("127.0.0.1", 0), server_module.QLGymHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        super().tearDown()

    def request(self, path, body=None, token=None, method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                method, path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": f"Bearer {token}"} if token else {}),
                })
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_trial_days_aliases(self):
        status, raw = self.request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, raw)
        token = json.loads(raw)["token"]
        want = (TODAY + timedelta(days=6)).isoformat()
        for payload in ({"trial_days": 7}, {"trialDays": 7}):
            with self.subTest(payload=payload):
                member = self.member()
                status, raw = self.request(
                    f"/api/members/{member['id']}/trial", payload,
                    token=token)
                self.assertEqual(status, 200, raw)
                self.assertEqual(
                    json.loads(raw)["trial_until"], want, raw)


if __name__ == "__main__":
    unittest.main()
