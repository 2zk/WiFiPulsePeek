import time
import unittest

from tests.support import DEFAULT_NOW_MS, FakeClock
from wpp.clock import SystemClock


class SystemClockTest(unittest.TestCase):
    def test_monotonic_does_not_go_backwards(self) -> None:
        clock = SystemClock()
        first = clock.monotonic()
        self.assertGreaterEqual(clock.monotonic(), first)

    def test_now_ms_is_utc_epoch_milliseconds(self) -> None:
        clock = SystemClock()
        self.assertAlmostEqual(clock.now_ms(), time.time() * 1000, delta=5000)
        self.assertIsInstance(clock.now_ms(), int)

    def test_sleep_with_zero_or_negative_returns_immediately(self) -> None:
        clock = SystemClock()
        started = time.monotonic()
        clock.sleep(0)
        clock.sleep(-1)
        self.assertLess(time.monotonic() - started, 0.5)


class FakeClockTest(unittest.TestCase):
    def test_default_now_is_2026_new_year_utc(self) -> None:
        self.assertEqual(FakeClock().now_ms(), DEFAULT_NOW_MS)

    def test_advance_moves_both_clocks(self) -> None:
        clock = FakeClock(monotonic=10.0, now_ms=1000)
        clock.advance(1.5)
        self.assertEqual(clock.monotonic(), 11.5)
        self.assertEqual(clock.now_ms(), 2500)

    def test_sleep_records_and_advances_without_waiting(self) -> None:
        clock = FakeClock(monotonic=0.0)
        started = time.monotonic()
        clock.sleep(60)
        clock.sleep(0)
        self.assertEqual(clock.sleeps, [60, 0])
        self.assertEqual(clock.monotonic(), 60.0)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_cannot_go_backwards(self) -> None:
        with self.assertRaises(ValueError):
            FakeClock().advance(-1)


if __name__ == "__main__":
    unittest.main()
