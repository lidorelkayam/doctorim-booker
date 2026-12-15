import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, time

from doctorim_booker.slots import AvailabilitySnapshot, PEDIATRIC_ROUTE, Slot, earliest_future_slot


class SlotTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 15)
        self.now = datetime(2026, 12, 15, 8, 15, tzinfo=UTC)
        self.past = Slot("past", "clinic-a", self.day, time(9, 30))
        self.first = Slot("first", "clinic-b", self.day, time(10, 30))
        self.second = Slot("second", "clinic-a", self.day, time(11))

    def test_selects_earliest_future_slot_in_jerusalem(self):
        snapshot = AvailabilitySnapshot(
            PEDIATRIC_ROUTE, True, (self.second, self.past, self.first, self.first),
        )
        self.assertEqual(earliest_future_slot(snapshot, now=self.now), self.first)

    def test_wrong_route_incomplete_list_and_stale_slot_are_not_actionable(self):
        snapshot = AvailabilitySnapshot(PEDIATRIC_ROUTE, True, (self.first,))
        for invalid in (
            replace(snapshot, complete=False),
            replace(snapshot, route=replace(PEDIATRIC_ROUTE, age_group="adult")),
            replace(snapshot, route=replace(PEDIATRIC_ROUTE, health_plan="other")),
            replace(snapshot, slots=(self.past,)),
            replace(snapshot, slots=(replace(self.first, clinic_id=""),)),
            replace(snapshot, slots=(self.first, replace(self.first, local_time=time(12)))),
        ):
            with self.subTest(snapshot=invalid):
                self.assertIsNone(earliest_future_slot(invalid, now=self.now))

    def test_ambiguous_and_nonexistent_wall_times_are_not_actionable(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        for day, local in ((date(2026, 3, 27), time(2, 30)), (date(2026, 10, 25), time(1, 30))):
            with self.subTest(day=day):
                slot = Slot("x", "clinic-a", day, local)
                self.assertIsNone(earliest_future_slot(
                    AvailabilitySnapshot(PEDIATRIC_ROUTE, True, (self.first, slot)), now=now,
                ))
