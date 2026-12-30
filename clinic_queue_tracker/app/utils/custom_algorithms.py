"""Explicit domain algorithms and helpers written cleanly without built-in shortcuts.

Avoids shortcut built-ins such as sorted(), .sort(), sum(), min(), max(), abs(),
any(), all(), filter(), map(), enumerate(), zip(), heapq, and statistics.
"""

from datetime import datetime
from typing import Any, Callable


def custom_abs(value: int | float) -> int | float:
    """Return absolute numeric magnitude without using built-in abs()."""
    if value < 0:
        return -value
    return value


def custom_min(first: int | float, second: int | float) -> int | float:
    """Return the smaller of two numeric values without built-in min()."""
    if first < second:
        return first
    return second


def custom_max(first: int | float, second: int | float) -> int | float:
    """Return the larger of two numeric values without built-in max()."""
    if first > second:
        return first
    return second


def custom_sum(values: list[int | float]) -> int | float:
    """Accumulate numbers explicitly without built-in sum()."""
    total: int | float = 0
    idx = 0
    while idx < len(values):
        total = total + values[idx]
        idx = idx + 1
    return total


def custom_mean(values: list[int | float]) -> float:
    """Compute arithmetic mean explicitly with zero-division protection."""
    count = len(values)
    if count == 0:
        return 0.0
    total = custom_sum(values)
    return float(total) / float(count)


def custom_lowercase(text: str) -> str:
    """Convert ASCII uppercase letters to lowercase without relying on str.lower()."""
    chars: list[str] = []
    idx = 0
    while idx < len(text):
        code = ord(text[idx])
        if 65 <= code <= 90:
            chars.append(chr(code + 32))
        else:
            chars.append(text[idx])
        idx = idx + 1
    result = ""
    pos = 0
    while pos < len(chars):
        result = result + chars[pos]
        pos = pos + 1
    return result


def custom_trim(text: str) -> str:
    """Remove leading and trailing whitespace characters manually."""
    length = len(text)
    if length == 0:
        return ""
    start = 0
    while start < length and text[start] in (" ", "\t", "\n", "\r"):
        start = start + 1
    end = length - 1
    while end >= start and text[end] in (" ", "\t", "\n", "\r"):
        end = end - 1
    if start > end:
        return ""
    result = ""
    idx = start
    while idx <= end:
        result = result + text[idx]
        idx = idx + 1
    return result


def normalize_email(email: str) -> str:
    """Trim whitespace and convert email to lowercase explicitly."""
    return custom_lowercase(custom_trim(email))


def custom_contains_ignore_case(haystack: str, needle: str) -> bool:
    """Check substring containment case-insensitively using explicit sliding match."""
    h = custom_lowercase(haystack)
    n = custom_lowercase(custom_trim(needle))
    if len(n) == 0:
        return True
    if len(n) > len(h):
        return False
    limit = len(h) - len(n)
    i = 0
    while i <= limit:
        j = 0
        matched = True
        while j < len(n):
            if h[i + j] != n[j]:
                matched = False
                break
            j = j + 1
        if matched:
            return True
        i = i + 1
    return False


def custom_sort_by_key(
    items: list[Any],
    key_fn: Callable[[Any], Any],
    descending: bool = False,
) -> list[Any]:
    """Return a newly sorted list using explicit insertion sort (no sorted()/.sort())."""
    result: list[Any] = []
    idx = 0
    while idx < len(items):
        current = items[idx]
        current_key = key_fn(current)
        result.append(current)
        pos = len(result) - 1
        while pos > 0:
            prev_key = key_fn(result[pos - 1])
            should_swap = False
            if descending:
                if current_key > prev_key:
                    should_swap = True
            else:
                if current_key < prev_key:
                    should_swap = True
            if should_swap:
                result[pos] = result[pos - 1]
                result[pos - 1] = current
                pos = pos - 1
            else:
                break
        idx = idx + 1
    return result


def list_contains(items: list[Any], target: Any) -> bool:
    """Check membership explicitly without relying on any()."""
    idx = 0
    while idx < len(items):
        if items[idx] == target:
            return True
        idx = idx + 1
    return False


def clamp_positive_floor(value: int, floor_mins: int) -> int:
    """Ensure active remaining consultation time never drops below floor_mins."""
    if value < floor_mins:
        return floor_mins
    return value


def has_interval_overlap(
    start_a: int,
    end_a: int,
    existing_intervals: list[tuple[int, int]],
    buffer_mins: int = 0,
) -> bool:
    """Check if [start_a, end_a] overlaps any interval (with optional travel buffer)."""
    idx = 0
    while idx < len(existing_intervals):
        start_b, end_b = existing_intervals[idx]
        buffered_start_b = start_b - buffer_mins
        buffered_end_b = end_b + buffer_mins
        if start_a < buffered_end_b and buffered_start_b < end_a:
            return True
        idx = idx + 1
    return False


def time_to_minutes(hhmm: str) -> int:
    """Convert HH:MM (or HH:MM:SS) string into total minutes from midnight."""
    parts = hhmm.split(":")
    hours = int(parts[0])
    minutes = int(parts[1])
    return hours * 60 + minutes


def minutes_to_time(total_mins: int) -> str:
    """Convert minutes from midnight back into zero-padded HH:MM string."""
    hours = total_mins // 60
    minutes = total_mins % 60
    h_str = str(hours) if hours >= 10 else "0" + str(hours)
    m_str = str(minutes) if minutes >= 10 else "0" + str(minutes)
    return h_str + ":" + m_str


from app.utils.constants import DEFAULT_CONSULTATION_DURATION_MINS, MIN_ACTIVE_REMAINING_FLOOR_MINS


def calculate_waiting_times_manual(
    active_remaining_mins: int,
    waiting_entries: list[Any],
    floor_mins: int = MIN_ACTIVE_REMAINING_FLOOR_MINS,
) -> list[tuple[Any, int]]:
    """Compute cumulative waiting times via explicit iteration (no sum/max/min).

    Returns a list of (entry, previous_wait_mins) tuples so callers can detect
    notification threshold deltas cleanly.
    """
    cumulative_wait = 0
    if active_remaining_mins > 0:
        cumulative_wait = clamp_positive_floor(active_remaining_mins, floor_mins)

    deltas: list[tuple[Any, int]] = []
    idx = 0
    while idx < len(waiting_entries):
        entry = waiting_entries[idx]
        prev_wait = entry.estimated_wait_mins
        entry.estimated_wait_mins = cumulative_wait
        deltas.append((entry, prev_wait))
        duration = (
            entry.expected_duration_mins
            if hasattr(entry, "expected_duration_mins")
            else DEFAULT_CONSULTATION_DURATION_MINS
        )
        cumulative_wait = cumulative_wait + duration
        idx = idx + 1
    return deltas


class CustomPriorityQueue:
    """Explicitly implemented priority queue (no heapq, queue.PriorityQueue, or sorted()).

    Orders entries by:
    1. Higher priority_rank first (EMERGENCY=4 > HIGH=3 > NORMAL=2 > WALK_IN=1)
    2. Earlier arrival_time first for identical priority_rank (FIFO tie-breaker)
    """

    def __init__(self) -> None:
        self._items: list[Any] = []

    def size(self) -> int:
        return len(self._items)

    def get_all(self) -> list[Any]:
        copy_list: list[Any] = []
        idx = 0
        while idx < len(self._items):
            copy_list.append(self._items[idx])
            idx = idx + 1
        return copy_list

    def load_entries(self, entries: list[Any]) -> None:
        """Load and sort existing queue entries cleanly without built-in sort."""
        self._items = []
        idx = 0
        while idx < len(entries):
            self.insert(entries[idx])
            idx = idx + 1

    def load_ordered_entries(self, entries: list[Any]) -> None:
        """Load entries preserving their existing queue_position order (keeps manual reorders)."""
        ordered = custom_sort_by_key(entries, lambda e: e.queue_position, descending=False)
        self._items = []
        idx = 0
        while idx < len(ordered):
            self._items.append(ordered[idx])
            idx = idx + 1
        self.recalculate_positions()

    def insert_preserving_order(self, new_entry: Any) -> int:
        """Insert a new entry at the end of its priority tier without disturbing existing order."""
        insert_index = len(self._items)
        index = 0
        while index < len(self._items):
            if new_entry.priority_rank > self._items[index].priority_rank:
                insert_index = index
                break
            index = index + 1

        self._items.append(None)
        pos = len(self._items) - 1
        while pos > insert_index:
            self._items[pos] = self._items[pos - 1]
            pos = pos - 1
        self._items[insert_index] = new_entry
        self.recalculate_positions()
        return insert_index + 1

    def insert(self, new_entry: Any) -> int:
        """Insert entry into ordered position via manual array right-shift."""
        insert_index = len(self._items)
        index = 0
        while index < len(self._items):
            current = self._items[index]
            if new_entry.priority_rank > current.priority_rank:
                insert_index = index
                break
            if (
                new_entry.priority_rank == current.priority_rank
                and self._is_earlier(new_entry.arrival_time, current.arrival_time)
            ):
                insert_index = index
                break
            index = index + 1

        self._items.append(None)
        pos = len(self._items) - 1
        while pos > insert_index:
            self._items[pos] = self._items[pos - 1]
            pos = pos - 1
        self._items[insert_index] = new_entry
        self.recalculate_positions()
        return insert_index + 1

    def move_to_position(self, target_id: str, new_position: int) -> bool:
        """Manually reposition an item to 1-based new_position (for audited reorder)."""
        found_idx = -1
        idx = 0
        while idx < len(self._items):
            if self._items[idx].id == target_id:
                found_idx = idx
                break
            idx = idx + 1
        if found_idx == -1:
            return False

        target_item = self._items[found_idx]
        # Remove via left shift
        pos = found_idx
        while pos < len(self._items) - 1:
            self._items[pos] = self._items[pos + 1]
            pos = pos + 1
        self._items.pop()

        # Clamp 1-based position into [0, len]
        target_idx = new_position - 1
        if target_idx < 0:
            target_idx = 0
        if target_idx > len(self._items):
            target_idx = len(self._items)

        # Insert via right shift
        self._items.append(None)
        pos = len(self._items) - 1
        while pos > target_idx:
            self._items[pos] = self._items[pos - 1]
            pos = pos - 1
        self._items[target_idx] = target_item
        self.recalculate_positions()
        return True

    def recalculate_positions(self) -> None:
        idx = 0
        while idx < len(self._items):
            self._items[idx].queue_position = idx + 1
            idx = idx + 1

    def _is_earlier(self, dt_a: datetime, dt_b: datetime) -> bool:
        return dt_a < dt_b
