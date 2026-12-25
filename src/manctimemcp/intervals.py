"""半开区间集合运算（[start, end)，整数秒）。"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence

Interval = tuple[int, int]


def normalize_interval(start: int, end: int) -> Interval | None:
    if end <= start:
        return None
    return (start, end)


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """合并重叠或首尾相接的区间，结果按起点升序且两两不相交。"""
    ordered = sorted((s, e) for s, e in intervals if e > s)
    if not ordered:
        return []
    merged: list[Interval] = []
    cur_start, cur_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            merged.append((cur_start, cur_end))
            cur_start, cur_end = start, end
    merged.append((cur_start, cur_end))
    return merged


def union_length(intervals: Iterable[Interval]) -> int:
    merged = merge_intervals(intervals)
    return sum(end - start for start, end in merged)


def merged_length(merged: Sequence[Interval]) -> int:
    return sum(end - start for start, end in merged)


def intersect_merged(a: Sequence[Interval], b: Sequence[Interval]) -> list[Interval]:
    """两个已合并有序区间集合的交集。"""
    result: list[Interval] = []
    i = 0
    j = 0
    while i < len(a) and j < len(b):
        start = max(a[i][0], b[j][0])
        end = min(a[i][1], b[j][1])
        if end > start:
            result.append((start, end))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return result


def subtract_merged(base: Sequence[Interval], remove: Sequence[Interval]) -> list[Interval]:
    """已合并有序集合 base 减去已合并有序集合 remove。"""
    result: list[Interval] = []
    j = 0
    for base_start, base_end in base:
        cursor = base_start
        while j < len(remove) and remove[j][1] <= cursor:
            j += 1
        k = j
        while k < len(remove) and remove[k][0] < base_end:
            rem_start, rem_end = remove[k]
            if rem_start > cursor:
                result.append((cursor, min(rem_start, base_end)))
            if rem_end > cursor:
                cursor = rem_end
            if cursor >= base_end:
                break
            k += 1
        if cursor < base_end:
            result.append((cursor, base_end))
    return result


def clip_merged(merged: Sequence[Interval], lo: int, hi: int) -> list[Interval]:
    """裁剪已合并有序区间集合到 [lo, hi)。"""
    if hi <= lo or not merged:
        return []
    result: list[Interval] = []
    for start, end in merged:
        if end <= lo:
            continue
        if start >= hi:
            break
        result.append((max(start, lo), min(end, hi)))
    return result


class MergedIndex:
    """针对已合并有序区间集合的二分查询。"""

    def __init__(self, merged: Sequence[Interval]) -> None:
        self._merged = list(merged)
        self._ends = [end for _, end in self._merged]

    def intersection_length(self, start: int, end: int) -> int:
        if end <= start or not self._merged:
            return 0
        index = bisect_right(self._ends, start)
        total = 0
        while index < len(self._merged):
            m_start, m_end = self._merged[index]
            if m_start >= end:
                break
            lo = max(start, m_start)
            hi = min(end, m_end)
            if hi > lo:
                total += hi - lo
            if m_end >= end:
                break
            index += 1
        return total

    def intersections(self, start: int, end: int) -> list[Interval]:
        if end <= start or not self._merged:
            return []
        result: list[Interval] = []
        index = bisect_right(self._ends, start)
        while index < len(self._merged):
            m_start, m_end = self._merged[index]
            if m_start >= end:
                break
            lo = max(start, m_start)
            hi = min(end, m_end)
            if hi > lo:
                result.append((lo, hi))
            if m_end >= end:
                break
            index += 1
        return result
