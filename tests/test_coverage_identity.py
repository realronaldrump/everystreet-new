from datetime import UTC, datetime, timedelta

from bson import BSON

from street_coverage.identity import trip_input_revision


def test_revision_survives_bson_millisecond_precision_and_timezone_roundtrip():
    when = datetime(2026, 9, 5, 12, 0, 0, 123456, tzinfo=UTC)
    trip = {
        "startTime": when,
        "endTime": when + timedelta(minutes=1),
        "matched_at": when,
        "coordinates": [{"timestamp": when}],
    }
    assert trip_input_revision(trip) == trip_input_revision(BSON.encode(trip).decode())


def test_real_sample_timing_change_invalidates_coverage_gap_decisions():
    when = datetime(2026, 9, 5, tzinfo=UTC)
    trip = {
        "coordinates": [
            {"timestamp": when},
            {"timestamp": when + timedelta(seconds=10)},
        ]
    }
    previous = trip_input_revision(trip)
    trip["coordinates"][1]["timestamp"] = when + timedelta(minutes=10)
    assert trip_input_revision(trip) != previous


def test_stationary_samples_and_multipart_traces_preserve_gap_timestamps():
    from core.coverage import trip_to_linestring_candidates

    start = datetime(2026, 9, 5, tzinfo=UTC)
    a, b, c, d = [[-107, 39 + i * 0.0001] for i in range(4)]
    for geometry, seconds in [
        ({"type": "LineString", "coordinates": [a, a, b, c, d]}, [0, 1, 3, 303, 306]),
        (
            {"type": "MultiLineString", "coordinates": [[a, b], [b, c, d]]},
            [0, 3, 5, 305, 306],
        ),
    ]:
        trip = {
            "gps": geometry,
            "coordinates": [
                {"timestamp": start + timedelta(seconds=second)} for second in seconds
            ],
        }
        [(line, matched)] = trip_to_linestring_candidates(trip)
        assert not matched
        assert [list(part.coords) for part in line.geoms] == [
            [tuple(a), tuple(b)],
            [tuple(c), tuple(d)],
        ]


def test_invalid_coordinate_breaks_the_trace_and_failed_match_is_not_reused():
    from core.coverage import trip_to_linestring_candidates

    gps = {
        "type": "LineString",
        "coordinates": [[0, 0], [0, 0.0002], None, [0, 0.0005], [0, 0.001]],
    }
    trip = {
        "gps": gps,
        "matchStatus": "error:failed",
        "matched_at": datetime.now(UTC),
        "matchedGps": {"type": "LineString", "coordinates": [[0, 0], [0, 0.001]]},
    }
    [(line, matched)] = trip_to_linestring_candidates(trip)
    assert not matched
    assert len(line.geoms) == 2
    assert trip_to_linestring_candidates(trip, "matched") == []
