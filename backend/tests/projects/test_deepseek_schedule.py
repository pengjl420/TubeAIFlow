from datetime import date, datetime, timezone
import unittest

from app.services.storyboard_generator.schedule import (
    BEIJING_TZ,
    DEFAULT_DEEPSEEK_EXECUTION_MODE,
    get_deepseek_window_status,
    is_deepseek_off_peak,
    is_peak_day,
    next_off_peak_start,
    next_peak_start,
    normalize_execution_mode,
)


def _bj(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=BEIJING_TZ)


class DeepSeekScheduleTest(unittest.TestCase):
    def test_default_execution_mode_is_off_peak(self) -> None:
        self.assertEqual(DEFAULT_DEEPSEEK_EXECUTION_MODE, "off_peak")
        self.assertEqual(normalize_execution_mode(None), "off_peak")
        self.assertEqual(normalize_execution_mode(""), "off_peak")
        self.assertEqual(normalize_execution_mode("unknown"), "off_peak")
        self.assertEqual(normalize_execution_mode("immediate"), "immediate")
        self.assertEqual(normalize_execution_mode("OFF_PEAK"), "off_peak")

    def test_weekday_peak_and_off_peak_boundaries(self) -> None:
        # 2026-05-06 is Wednesday (first non-holiday weekday after Labor Day)
        self.assertTrue(is_peak_day(date(2026, 5, 6)))

        # Before 09:00 -> off-peak
        self.assertTrue(is_deepseek_off_peak(_bj(2026, 5, 6, 8, 59)))
        # 09:00–12:00 -> peak
        self.assertFalse(is_deepseek_off_peak(_bj(2026, 5, 6, 9, 0)))
        self.assertFalse(is_deepseek_off_peak(_bj(2026, 5, 6, 11, 59)))
        # 12:00–14:00 -> off-peak (lunch break)
        self.assertTrue(is_deepseek_off_peak(_bj(2026, 5, 6, 12, 0)))
        self.assertTrue(is_deepseek_off_peak(_bj(2026, 5, 6, 13, 59)))
        # 14:00–18:00 -> peak
        self.assertFalse(is_deepseek_off_peak(_bj(2026, 5, 6, 14, 0)))
        self.assertFalse(is_deepseek_off_peak(_bj(2026, 5, 6, 17, 59)))
        # 18:00 onwards -> off-peak
        self.assertTrue(is_deepseek_off_peak(_bj(2026, 5, 6, 18, 0)))
        self.assertTrue(is_deepseek_off_peak(_bj(2026, 5, 6, 23, 59)))

    def test_weekends_are_off_peak_all_day(self) -> None:
        # 2026-05-09 Saturday, 2026-05-10 Sunday
        for day in (date(2026, 5, 9), date(2026, 5, 10)):
            self.assertFalse(is_peak_day(day))
            self.assertTrue(is_deepseek_off_peak(_bj(day.year, day.month, day.day, 10, 0)))
            self.assertTrue(is_deepseek_off_peak(_bj(day.year, day.month, day.day, 15, 30)))

    def test_chinese_statutory_holidays_are_off_peak_all_day(self) -> None:
        # 2026-02-16 (Spring Festival Monday), 2026-05-01 (Labor Day Friday),
        # 2026-10-01 (National Day Thursday), 2027-02-08 (Spring Festival Monday)
        for day in (
            date(2026, 2, 16),
            date(2026, 5, 1),
            date(2026, 10, 1),
            date(2027, 2, 8),
        ):
            self.assertFalse(is_peak_day(day))
            self.assertTrue(is_deepseek_off_peak(_bj(day.year, day.month, day.day, 10, 0)))
            self.assertTrue(is_deepseek_off_peak(_bj(day.year, day.month, day.day, 15, 0)))

    def test_utc_timestamp_is_converted_to_beijing_time(self) -> None:
        # 2026-05-06 02:00 UTC == 2026-05-06 10:00 Beijing (peak)
        self.assertFalse(is_deepseek_off_peak(datetime(2026, 5, 6, 2, 0, tzinfo=timezone.utc)))
        # 2026-05-06 04:00 UTC == 2026-05-06 12:00 Beijing (off-peak)
        self.assertTrue(is_deepseek_off_peak(datetime(2026, 5, 6, 4, 0, tzinfo=timezone.utc)))

    def test_next_window_transitions_and_status_payload(self) -> None:
        morning_peak = _bj(2026, 5, 6, 10, 15)
        self.assertEqual(next_off_peak_start(morning_peak), _bj(2026, 5, 6, 12, 0))
        self.assertIsNone(next_peak_start(morning_peak))
        status_peak = get_deepseek_window_status(morning_peak)
        self.assertFalse(status_peak.is_off_peak)
        self.assertEqual(status_peak.next_off_peak_at, _bj(2026, 5, 6, 12, 0).isoformat())
        self.assertIn("12:00", status_peak.label)

        afternoon_peak = _bj(2026, 5, 6, 15, 0)
        self.assertEqual(next_off_peak_start(afternoon_peak), _bj(2026, 5, 6, 18, 0))

        lunch_off_peak = _bj(2026, 5, 6, 12, 30)
        self.assertIsNone(next_off_peak_start(lunch_off_peak))
        self.assertEqual(next_peak_start(lunch_off_peak), _bj(2026, 5, 6, 14, 0))
        status_off = get_deepseek_window_status(lunch_off_peak)
        self.assertTrue(status_off.is_off_peak)
        self.assertIn("半价", status_off.label)

        # Friday evening skips weekend -> Monday 09:00
        friday_evening = _bj(2026, 5, 8, 19, 0)
        self.assertEqual(next_peak_start(friday_evening), _bj(2026, 5, 11, 9, 0))


if __name__ == "__main__":
    unittest.main()
