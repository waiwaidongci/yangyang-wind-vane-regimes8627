"""Pure suite for the incidence trial-sweep engine (no database)."""
import pytest

from src.domain import sweep


PATTERN = {
    "run_id": "11111111-1111-1111-1111-111111111111",
    "dataset_sha256": "a" * 64,
    "mode_catalog": [
        {"mode": "low-pressure-radius", "sweep_points": 91, "representative_sweep_id": "x",
         "median_pressure_radius": 0.42},
        {"mode": "high-pressure-radius", "sweep_points": 89, "representative_sweep_id": "y",
         "median_pressure_radius": 1.21},
    ],
}
LOW = "low-pressure-radius"
HIGH = "high-pressure-radius"
ANGLES = [-6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0]


def reading(lead, trail=0.0, incidence=0.0):
    return {"lead_cp": lead, "trail_cp": trail, "incidence_deg": incidence}


def low(position=0.0):
    return reading(0.4, position)


def high(position=0.0):
    return reading(1.2, position)


def ledger(*items, start=1):
    return [{"ledger_id": start + index, **item} for index, item in enumerate(items)]


def readings_for(modes):
    events = []
    for index, mode in enumerate(modes):
        value = low() if mode == LOW else high()
        for direction in ("up", "down"):
            events.append({"kind": "reading", "angle_index": index,
                           "direction": direction, "reading": value})
    return ledger(*events)


def post(events, *items):
    """Append events after the existing ledger, continuing its numbering."""
    return events + ledger(*items, start=events[-1]["ledger_id"] + 1 if events else 1)


def test_validate_plan_rejects_non_increasing_and_out_of_range():
    with pytest.raises(ValueError):
        sweep.validate_plan([0, 0])
    with pytest.raises(ValueError):
        sweep.validate_plan([19])
    with pytest.raises(ValueError):
        sweep.validate_plan([])


def test_mode_anchors_preserve_approved_order():
    anchors = sweep.mode_anchors(PATTERN)
    assert [name for name, _ in anchors] == [LOW, HIGH]


def test_bidirectional_agreement_confirms_step():
    outcome = sweep.verdict(0, {(0, "up"): low(), (0, "down"): low()}, {}, sweep.mode_anchors(PATTERN))
    assert outcome["confirmed"] and outcome["mode"] == LOW


def test_bidirectional_disagreement_does_not_confirm():
    outcome = sweep.verdict(0, {(0, "up"): low(), (0, "down"): high()}, {}, sweep.mode_anchors(PATTERN))
    assert not outcome["confirmed"] and outcome["mode"] is None


def test_missing_direction_does_not_confirm():
    outcome = sweep.verdict(0, {(0, "up"): low()}, {}, sweep.mode_anchors(PATTERN))
    assert not outcome["confirmed"] and outcome["reason"] == "missing_down"


def test_stable_segments_are_contiguous_and_unique_mode():
    modes = [LOW, LOW, HIGH, HIGH, HIGH, LOW, LOW]
    state = sweep.replay(ANGLES, readings_for(modes), PATTERN)
    assert state["segments"] == [
        {"start": 0, "end": 1, "mode": LOW, "steps": 2},
        {"start": 2, "end": 4, "mode": HIGH, "steps": 3},
        {"start": 5, "end": 6, "mode": LOW, "steps": 2},
    ]


def test_adjacent_same_direction_links_are_present_in_graph():
    events = readings_for([LOW] * len(ANGLES))
    points = {}
    for event in events:
        if event["kind"] == "reading":
            points[(event["angle_index"], event["direction"])] = event["reading"]
    graph, links = sweep.linked_graph(ANGLES, points, 8)
    assert links == 2 * (len(ANGLES) - 1)
    for index in range(len(ANGLES) - 1):
        # every same-direction adjacent pair is linked in both directions
        position = {key: order for order, key in enumerate(
            [(i, d) for i in range(len(ANGLES)) for d in ("up", "down")])}
        left, right = position[(index, "up")], position[(index + 1, "up")]
        assert graph[left, right] > 0 and graph[right, left] > 0


def test_advance_walks_confirmed_segments_and_stops_at_break():
    modes = [LOW, LOW, HIGH, HIGH]
    events = post(readings_for(modes), {"kind": "advance"}, {"kind": "advance"})
    state = sweep.replay(ANGLES, events, PATTERN)
    assert [step["angle"] for step in state["steps"]] == [ANGLES[0], ANGLES[1]]
    assert state["position"] == 1
    assert state["state"] == "suspended" and state["reason"] == "segment_discontinuity"


def test_ledger_advance_across_a_segment_break_is_rejected():
    modes = [LOW, LOW, HIGH, HIGH]
    with pytest.raises(ValueError):
        sweep.replay(ANGLES, post(readings_for(modes), {"kind": "advance"},
                                  {"kind": "advance"}, {"kind": "advance"}), PATTERN)


def test_advance_holds_when_next_angle_is_not_part_of_the_segment():
    events = post(readings_for([LOW, HIGH]), {"kind": "advance"})
    state = sweep.replay([-6.0, -4.0], events, PATTERN)
    assert state["position"] == 0
    assert state["state"] == "suspended" and state["reason"] == "segment_discontinuity"


def test_late_retest_replaces_reading_at_same_angle_and_direction():
    events = post(readings_for([LOW, LOW, LOW]),
                  {"kind": "reading", "angle_index": 0, "direction": "down", "reading": high()})
    live = {}
    for event in sorted(events, key=lambda item: item["ledger_id"]):
        if event["kind"] == "reading":
            live[(event["angle_index"], event["direction"])] = event["reading"]
    outcome = sweep.verdict(0, live, {}, sweep.mode_anchors(PATTERN))
    assert not outcome["confirmed"]


def test_reclassify_overrules_live_confirmation():
    events = post(readings_for([LOW, LOW, LOW]),
                  {"kind": "reclassify", "angle_index": 1, "mode": HIGH})
    state = sweep.replay(ANGLES, events, PATTERN)
    assert state["segments"][0] == {"start": 0, "end": 0, "mode": LOW, "steps": 1}
    assert state["segments"][1] == {"start": 1, "end": 1, "mode": HIGH, "steps": 1}


def test_walked_steps_keep_original_verdict_after_reclassify():
    events = post(readings_for([LOW, LOW, HIGH, HIGH]),
                  {"kind": "advance"}, {"kind": "advance"},
                  {"kind": "reclassify", "angle_index": 1, "mode": HIGH})
    state = sweep.replay(ANGLES, events, PATTERN)
    # the walked step at angle 1 was recorded as LOW before the re-classification
    assert [step["mode"] for step in state["steps"]] == [LOW, LOW]
    # live verdict now says HIGH, so the segment layout moves with the re-classification
    assert state["segments"][1]["mode"] == HIGH


def test_suspension_and_supplementary_reading_resume():
    events = post(readings_for([LOW, LOW]),
                  {"kind": "reading", "angle_index": 1, "direction": "down", "reading": high()})
    # angle 1 loses bidirectional confirmation
    live = sweep.replay([-6.0, -4.0], events, PATTERN)
    assert live["segments"] == [{"start": 0, "end": 0, "mode": LOW, "steps": 1}]
    resumed = sweep.replay([-6.0, -4.0], post(events,
        {"kind": "reading", "angle_index": 1, "direction": "down", "reading": low()}), PATTERN)
    assert resumed["segments"][0] == {"start": 0, "end": 1, "mode": LOW, "steps": 2}


def test_ledger_race_resolved_by_posting_order():
    # re-classification posted before advancement lets the advance see the new mode
    before = post(readings_for([LOW, LOW, LOW]),
                  {"kind": "reading", "angle_index": 0, "direction": "down", "reading": high()},
                  {"kind": "reclassify", "angle_index": 0, "mode": HIGH},
                  {"kind": "advance"})
    state = sweep.replay(ANGLES, before, PATTERN)
    assert state["position"] == 0 and state["steps"][0]["mode"] == HIGH

    # an advance posted before the re-classification cannot have been validated
    # against the new mode, so such a ledger is rejected on replay
    racing = post(readings_for([LOW, LOW, LOW]),
                  {"kind": "reading", "angle_index": 0, "direction": "down", "reading": high()},
                  {"kind": "advance"},
                  {"kind": "reclassify", "angle_index": 0, "mode": HIGH})
    with pytest.raises(ValueError):
        sweep.replay(ANGLES, racing, PATTERN)


def test_read_back_records_both_readings_and_approved_version():
    events = post(readings_for([LOW, LOW, LOW]), {"kind": "advance"})
    state = sweep.replay(ANGLES, events, PATTERN)
    step = state["steps"][0]
    assert step["up"]["reading"] == low()
    assert step["down"]["reading"] == low()
    assert step["pattern"]["run_id"] == PATTERN["run_id"]
    assert step["pattern"]["dataset_sha256"] == PATTERN["dataset_sha256"]
    assert step["pattern"]["mode_catalog"] == PATTERN["mode_catalog"]
    assert step["ledger_id"] == max(event["ledger_id"] for event in events)


def test_pending_before_any_reading_and_completed_at_course_end():
    assert sweep.replay(ANGLES, [], PATTERN)["state"] == "pending"
    events = post(readings_for([LOW] * len(ANGLES)), *[{"kind": "advance"} for _ in ANGLES])
    assert sweep.replay(ANGLES, events, PATTERN)["state"] == "completed"
