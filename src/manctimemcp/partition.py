"""按所有起止边界切分，区间内重复记录只算一次。"""

from collections import Counter
from heapq import heappop, heappush
from itertools import chain
from math import inf
from collections.abc import Iterable, Iterator
from typing import Hashable

from .intervals import Interval


def partition(
    records: Iterable[tuple[int, int, Hashable]],
) -> Iterator[tuple[int, int, frozenset]]:
    """输入按开始时间递增，只保留尚未结束的记录。"""
    pending = []
    counts = Counter()
    previous = None
    # 末尾哨兵触发所有剩余结束事件。
    for index, (start, end, key) in enumerate(chain(records, [(inf, inf, None)])):
        while pending and pending[0][0] <= start:
            point, _, finished = heappop(pending)
            if previous < point:
                yield previous, point, frozenset(counts)
            counts[finished] -= 1
            if not counts[finished]:
                del counts[finished]
            previous = point
        if counts and previous < start:
            yield previous, start, frozenset(counts)
        previous = start
        if end > start:
            heappush(pending, (end, index, key))
            counts[key] += 1


def tag_coverage(groups: dict[tuple[str, ...], list[Interval]], active_seconds: int) -> dict:
    covered = overlap = 0
    rows = ((s, e, labels) for labels, spans in groups.items() for s, e in spans)
    for start, end, keys in partition(sorted(rows)):
        covered += end - start
        if len(keys) > 1:
            overlap += end - start
    return {
        "source": "tags",
        "covered_seconds": covered,
        "untagged_seconds": active_seconds - covered,
        "overlapping_combinations_seconds": overlap,
    }
