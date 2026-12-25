from manctimemcp.partition import tag_coverage


def test_duplicate_records_and_multi_label_combinations():
    groups = {("Work", "Study"): [(0, 10), (5, 15)], ("Game",): [(8, 18)]}
    assert tag_coverage(groups, 20) == {
        "source": "tags", "covered_seconds": 18, "untagged_seconds": 2,
        "overlapping_combinations_seconds": 7,
    }


def test_tag_coverage_before_pagination(service_factory, fixed_db):
    result = service_factory(fixed_db).get_tag_summary(
        "2026-12-24T09:00:00", "2026-12-24T10:00:00", offset=1
    )
    assert not result["items"]
    assert result["coverage"]["covered_seconds"] == 1500
    assert result["coverage"]["untagged_seconds"] == 1500
