import unittest
from datetime import timedelta

from app import services


class Audit253TimeFixes(unittest.TestCase):
    def test_queued_subscription_days_remaining_not_above_total(self):
        start = services.today() + timedelta(days=10)
        end = start + timedelta(days=30)
        sub = services._decorate_subscription({
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "sessions_total": None,
            "sessions_used": 0,
        })
        self.assertEqual(sub["total_days"], 31)
        self.assertEqual(sub["days_remaining"], 31)


if __name__ == "__main__":
    unittest.main()
