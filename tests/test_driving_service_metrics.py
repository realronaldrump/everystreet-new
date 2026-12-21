import pytest

from driving.services.driving_service import _segment_midpoint_coords


def test_segment_midpoint_follows_polyline_length() -> None:
    geometry = {
        "type": "LineString",
        "coordinates": [[0.0, 0.0], [0.0, 10.0], [10.0, 10.0], [10.0, 0.0]],
    }

    assert _segment_midpoint_coords(geometry) == pytest.approx((5.0, 10.0))


def test_partial_street_targets_longest_missing_section_by_distance():
    geometry = {
        "type": "LineString",
        "coordinates": [[-100, 60], [-99.998, 60], [-99.998, 60.001]],
    }
    midpoint = _segment_midpoint_coords(geometry, [[0, 0.5], [0.6, 0.7]])
    assert midpoint == pytest.approx((-99.998, 60.0007), abs=0.000002, rel=0)
    assert _segment_midpoint_coords(geometry, [[0, 1]]) is None
