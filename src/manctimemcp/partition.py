"""按所有起止边界切分，区间内重复记录只算一次。"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from typing import Hashable

from .intervals import Interval


def partition(
    records: Iterable[tuple[int, int, Hashable]],
) -> Iterator[tuple[int, int, frozenset]]:
    events = defaultdict(list)
    for start, end, key in records:
        if end > start:
            events[start].append((key, 1))
            events[end].append((key, -1))
    counts = Counter()
    previous = None
    for point in sorted(events):
        if previous is not None and counts:
            yield previous, point, frozenset(counts)
        for key, delta in events[point]:
            counts[key] += delta
            if counts[key] == 0:
                del counts[key]
        previous = point


def tag_coverage(groups: dict[tuple[str, ...], list[Interval]], active_seconds: int) -> dict:
    covered = overlap = 0
    rows = ((s, e, labels) for labels, spans in groups.items() for s, e in spans)
    for start, end, keys in partition(rows):
        covered += end - start
        if len(keys) > 1:
            overlap += end - start
    return {
        "source": "tags",
        "covered_seconds": covered,
        "untagged_seconds": active_seconds - covered,
        "overlapping_combinations_seconds": overlap,
    }
