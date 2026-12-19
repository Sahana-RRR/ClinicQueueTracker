"""Unit tests for explicit custom algorithms written without built-in shortcuts."""

from dataclasses import dataclass
from datetime import datetime

from app.utils.custom_algorithms import (
    CustomPriorityQueue,
    calculate_waiting_times_manual,
    clamp_positive_floor,
    custom_abs,
    custom_contains_ignore_case,
    custom_max,
    custom_mean,
    custom_min,
    custom_sort_by_key,
    custom_sum,
    has_interval_overlap,
    normalize_email,
)


@dataclass
class DummyEntry:
    id: str
    priority_rank: int
    arrival_time: datetime
    expected_duration_mins: int = 15
    queue_position: int = 0
    estimated_wait_mins: int = 0


def test_math_and_string_helpers():
    assert custom_abs(-14) == 14
    assert custom_abs(9) == 9
    assert custom_min(10, 4) == 4
    assert custom_max(10, 4) == 10
    assert custom_sum([10, 15, 20]) == 45
    assert custom_mean([]) == 0.0
    assert custom_mean([10, 20, 30]) == 20.0
    assert normalize_email("  User.Name@Clinic.COM  ") == "user.name@clinic.com"
    assert custom_contains_ignore_case("Meenakshi Iyer", "naksh") is True
    assert custom_contains_ignore_case("Meenakshi Iyer", "xyz") is False


def test_custom_sort_and_interval_overlap():
    items = [{"n": 30}, {"n": 10}, {"n": 20}]
    asc = custom_sort_by_key(items, lambda x: x["n"], descending=False)
    desc = custom_sort_by_key(items, lambda x: x["n"], descending=True)
    assert [asc[0]["n"], asc[1]["n"], asc[2]["n"]] == [10, 20, 30]
    assert [desc[0]["n"], desc[1]["n"], desc[2]["n"]] == [30, 20, 10]

    # Exact adjacent slots do not overlap with buffer=0, DO overlap with travel buffer=60
    assert has_interval_overlap(600, 630, [(630, 660)], buffer_mins=0) is False
    assert has_interval_overlap(600, 630, [(630, 660)], buffer_mins=60) is True
    assert has_interval_overlap(600, 630, [(700, 730)], buffer_mins=60) is False


def test_custom_priority_queue_ordering_and_reposition():
    pq = CustomPriorityQueue()
    t1 = datetime(2026, 12, 10, 9, 0)
    t2 = datetime(2026, 12, 10, 9, 5)
    t3 = datetime(2026, 12, 10, 9, 10)

    n1 = DummyEntry("n1", 2, t1)
    w1 = DummyEntry("w1", 1, t1)
    e2 = DummyEntry("e2", 4, t3)
    e1 = DummyEntry("e1", 4, t2)

    pq.insert(w1)
    pq.insert(n1)
    pq.insert(e2)
    pq.insert(e1)

    ordered = pq.get_all()
    assert [ordered[0].id, ordered[1].id, ordered[2].id, ordered[3].id] == ["e1", "e2", "n1", "w1"]
    assert [ordered[0].queue_position, ordered[3].queue_position] == [1, 4]

    pq.move_to_position("w1", 2)
    reordered = pq.get_all()
    assert [reordered[0].id, reordered[1].id, reordered[2].id, reordered[3].id] == ["e1", "w1", "e2", "n1"]


def test_waiting_time_calculation_with_positive_floor():
    assert clamp_positive_floor(-7, 3) == 3
    assert clamp_positive_floor(12, 3) == 12

    q = [
        DummyEntry("a", 2, datetime(2026, 12, 10, 9, 0), expected_duration_mins=10),
        DummyEntry("b", 2, datetime(2026, 12, 10, 9, 1), expected_duration_mins=20),
    ]
    calculate_waiting_times_manual(active_remaining_mins=5, waiting_entries=q, floor_mins=3)
    assert q[0].estimated_wait_mins == 5
    assert q[1].estimated_wait_mins == 15
