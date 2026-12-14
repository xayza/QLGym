import tempfile
import unittest
from pathlib import Path

from app import lan_device
from app.db import init_db


class Audit255LanFixes(unittest.TestCase):
    def test_manual_ip_pasted_url_and_fullwidth_digits(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = init_db(Path(tmp) / "t.db")
            seen = []

            def connector(ip, port, timeout):
                seen.append(ip)
                return "" if port == 4370 else None

            result = lan_device.scan_and_save(
                conn, "http://１９２.168.1.50:8080/", connector=connector)
            self.assertEqual(result["device_ip"], "192.168.1.50")
            self.assertTrue(seen)
            self.assertEqual(set(seen), {"192.168.1.50"})
            conn.close()


if __name__ == "__main__":
    unittest.main()
