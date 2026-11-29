"""Incidence-angle trial sweep orders for the model commissioning station.

The brief in one place:

* an order is issued against an **approved flow-mode map** (获批流态图).  The map
  fixes the two mode anchors (mode name and median pressure radius) that every
  reading is compared against, and the exact approved run that was used.
* every planned angle is swept twice: once upward (升扫) and once downward
  (降扫).  Both readings of one angle form one *step*.  A step is **confirmed**
  (双向确认) only when both readings resolve to the same flow mode.
* same-direction readings at adjacent planned angles carry a link in the
  nearest-neighbour graph ("相邻计划角度的同向测点在近邻图上各有边"), so a
  confirmed step can only continue into an adjacent confirmed step.  Maximal
  contiguous runs of confirmed steps are the **stable segments** (稳段).
* re-tests replace the reading at the same angle and direction ("晚到的复测记录
  替换同角同向读数").  Replacement is by ledger order, not arrival order.
* a review re-classification (改判) overrules the mode of one angle for live
  confirmation and for steps not yet walked.  Steps already walked keep the
  verdict they were recorded with ("已走角度保留各步原判").
* the order suspends when the current position loses bidirectional
  confirmation; a supplementary reading that restores confirmation resumes it.
* re-classification and advancement are concurrent; the ledger posting order
  ("以落账先后为准") decides who sees what.

Everything in this module is pure: it takes an append-only ledger of events and
replays it deterministically.  Persistence, roles and transactions live in
``src.services.sweep_orders``.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import StandardScaler


DIRECTIONS = ("up", "down")
CHANNELS = ("lead_cp", "trail_cp", "incidence_deg")
CHANNEL_WEIGHTS = (1.0, 1.0, 0.2)
EVENT_KINDS = ("reading", "reclassify", "advance")
LOW, HIGH = "low-pressure-radius", "high-pressure-radius"


def pressure_radius(reading):
    lead = float(reading["lead_cp"])
    trail = float(reading["trail_cp"])
    radius = math.hypot(lead, trail)
    if not math.isfinite(radius):
        raise ValueError("The reading produced a non-finite pressure radius.")
    return radius


def validate_plan(angles):
    """Planned angles are a strictly increasing course inside the input range."""
    values = [float(angle) for angle in angles]
    if not values:
        raise ValueError("A trial sweep order needs at least one planned angle.")
    for angle in values:
        if not math.isfinite(angle) or not -18 <= angle <= 18:
            raise ValueError("Planned angles must lie between -18 and 18 degrees.")
    for previous, current in zip(values, values[1:]):
        if current <= previous:
            raise ValueError("Planned angles must increase strictly.")
    return values


def mode_anchors(pattern):
    """Ordered ``(low, high)`` mode names and median radii from the approved map."""
    catalog = pattern["mode_catalog"]
    modes = sorted(catalog, key=lambda mode: float(mode["median_pressure_radius"]))
    if len(modes) != 2:
        raise ValueError("The approved flow-mode map must name exactly two modes.")
    anchors = [(str(mode["mode"]), float(mode["median_pressure_radius"])) for mode in modes]
    if anchors[0][1] >= anchors[1][1]:
        raise ValueError("The approved mode anchors are not ordered.")
    return anchors


def classify_radius(reading, anchors):
    """Assign one reading to the nearest approved mode anchor by pressure radius."""
    radius = pressure_radius(reading)
    low_name, low_radius = anchors[0]
    high_name, high_radius = anchors[1]
    boundary = (low_radius + high_radius) / 2.0
    return low_name if radius <= boundary else high_name


def _points(angles, readings):
    """Present readings in course order, up before down at each planned angle."""
    points = []
    keys = []
    for index in range(len(angles)):
        for direction in DIRECTIONS:
            reading = readings.get((index, direction))
            if reading is not None:
                keys.append((index, direction))
                points.append([float(reading[field]) for field in CHANNELS])
    return np.asarray(points, dtype=float), keys


def linked_graph(angles, readings, neighbors):
    """Nearest-neighbour graph augmented with same-direction adjacent links.

    Returns ``(graph, link_count)``.  Every adjacent pair of planned angles that
    carries readings in the same direction contributes a guaranteed edge, which
    is what lets a confirmed step continue into its neighbour rather than
    fragment the graph.
    """
    features, keys = _points(angles, readings)
    count = len(keys)
    if count < 2:
        return csr_matrix((count, count)), 0
    transformed = StandardScaler().fit_transform(features) * np.array(CHANNEL_WEIGHTS)
    width = min(int(neighbors), count - 1)
    neighbours = NearestNeighbors(n_neighbors=width).fit(transformed)
    distances, indexes = neighbours.kneighbors()
    local_scale = np.maximum(distances[:, -1], 1e-9)
    weights = np.exp(-(distances ** 2) / (local_scale[:, None] * local_scale[indexes]))
    directed = csr_matrix(
        (weights.ravel(), (np.repeat(np.arange(count), width), indexes.ravel())),
        shape=(count, count),
    )
    graph = directed.maximum(directed.T).tocsr()

    position = {key: order for order, key in enumerate(keys)}
    links = []
    for index in range(len(angles) - 1):
        for direction in DIRECTIONS:
            left = position.get((index, direction))
            right = position.get((index + 1, direction))
            if left is not None and right is not None:
                links.append((left, right))
    if links:
        rows = np.array([pair[0] for pair in links] + [pair[1] for pair in links])
        cols = np.array([pair[1] for pair in links] + [pair[0] for pair in links])
        added = csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(count, count))
        graph = graph.maximum(added).tocsr()
    return graph, len(links)


def graph_evidence(angles, readings, neighbors=8):
    """Connectivity diagnostics for the sweep graph of the current readings."""
    graph, links = linked_graph(angles, readings, neighbors)
    if graph.shape[0] == 0:
        components = 0
    else:
        components, _ = connected_components(graph, directed=False)
    return {
        "points": int(graph.shape[0]),
        "same_direction_links": int(links),
        "connected_components": int(components),
    }


def verdict(angle_index, readings, overrides, anchors):
    """Resolve the bidirectional confirmation of one planned angle.

    A reviewer re-classification is authoritative for live confirmation; the two
    readings still need to exist, and their raw modes stay visible for read-back.
    Without a re-classification the two readings must resolve to the same
    approved mode.
    """
    up = readings.get((angle_index, "up"))
    down = readings.get((angle_index, "down"))
    raw_up = classify_radius(up, anchors) if up is not None else None
    raw_down = classify_radius(down, anchors) if down is not None else None
    missing = [direction for direction, reading in (("up", up), ("down", down)) if reading is None]
    if missing:
        return {
            "angle_index": angle_index,
            "confirmed": False,
            "reclassified": False,
            "reason": "missing_" + "_".join(missing),
            "up_mode": raw_up,
            "down_mode": raw_down,
            "mode": None,
        }
    override = overrides.get(angle_index)
    if override is not None:
        return {
            "angle_index": angle_index,
            "confirmed": True,
            "reclassified": True,
            "reason": "reclassified",
            "up_mode": raw_up,
            "down_mode": raw_down,
            "mode": override,
        }
    confirmed = raw_up == raw_down
    return {
        "angle_index": angle_index,
        "confirmed": confirmed,
        "reclassified": False,
        "reason": "agreed" if confirmed else "disagreed",
        "up_mode": raw_up,
        "down_mode": raw_down,
        "mode": raw_up if confirmed else None,
    }


def stable_segments(angles, readings, overrides, anchors):
    """Maximal contiguous runs of confirmed steps and their shared mode."""
    segments = []
    opened = None
    for index in range(len(angles)):
        outcome = verdict(index, readings, overrides, anchors)
        if outcome["confirmed"] and opened is not None and opened["mode"] == outcome["mode"]:
            opened["end"] = index
            opened["steps"] += 1
            continue
        if opened is not None:
            segments.append(opened)
            opened = None
        if outcome["confirmed"]:
            opened = {
                "start": index,
                "end": index,
                "mode": outcome["mode"],
                "steps": 1,
            }
    if opened is not None:
        segments.append(opened)
    return segments


def _record_step(angles, angle_index, readings, overrides, anchors, pattern, ledger_id):
    outcome = verdict(angle_index, readings, overrides, anchors)
    if not outcome["confirmed"]:
        raise ValueError("The next planned angle is not bidirectionally confirmed.")
    return {
        "angle_index": angle_index,
        "angle": float(angles[angle_index]),
        "mode": outcome["mode"],
        "reclassified": outcome["reclassified"],
        "up": {
            "reading": dict(readings[(angle_index, "up")]),
            "mode": outcome["up_mode"],
        },
        "down": {
            "reading": dict(readings[(angle_index, "down")]),
            "mode": outcome["down_mode"],
        },
        # 按单回读每步采用的两向测点和获批版。
        "pattern": {
            "run_id": str(pattern["run_id"]),
            "dataset_sha256": str(pattern["dataset_sha256"]),
            "mode_catalog": [dict(mode) for mode in pattern["mode_catalog"]],
        },
        "ledger_id": int(ledger_id),
    }


def replay(angles, events, pattern, neighbors=8):
    """Replay an append-only ledger in posting order and derive order state.

    Ledger rows may arrive as the database ``id`` column or as ``ledger_id``;
    both name the same posting order.
    """
    course = validate_plan(angles)
    anchors = mode_anchors(pattern)
    readings = {}
    overrides = {}
    steps = []
    position = -1

    def posting(event):
        value = event["ledger_id"] if "ledger_id" in event else event["id"]
        return int(value)

    for event in sorted(events, key=posting):
        kind = event["kind"]
        if kind == "reading":
            index = int(event["angle_index"])
            direction = event["direction"]
            if not 0 <= index < len(course):
                raise ValueError("The reading refers to an angle outside the order.")
            if direction not in DIRECTIONS:
                raise ValueError("The sweep direction must be up or down.")
            readings[(index, direction)] = dict(event["reading"])
        elif kind == "reclassify":
            index = int(event["angle_index"])
            if not 0 <= index < len(course):
                raise ValueError("The re-classification refers to an angle outside the order.")
            overrides[index] = str(event["mode"])
        elif kind == "advance":
            target = position + 1
            if target >= len(course):
                continue
            outcome = verdict(target, readings, overrides, anchors)
            if not outcome["confirmed"]:
                raise ValueError("The ledger advances onto an unconfirmed angle.")
            if position >= 0:
                current = verdict(position, readings, overrides, anchors)
                if current["mode"] != outcome["mode"]:
                    raise ValueError("The ledger advances across a stable-segment boundary.")
            steps.append(_record_step(course, target, readings, overrides, anchors, pattern, posting(event)))
            position = target
        else:
            raise ValueError(f"Unknown sweep ledger event: {kind}.")
    state, blocked_at, reason = derive_state(course, readings, overrides, anchors, position)
    return {
        "angles": course,
        "position": position,
        "state": state,
        "blocked_at": blocked_at,
        "reason": reason,
        "steps": steps,
        "segments": stable_segments(course, readings, overrides, anchors),
        "evidence": graph_evidence(course, readings, neighbors),
    }


def derive_state(angles, readings, overrides, anchors, position):
    """Derive pending / running / suspended / completed from live confirmation.

    * losing confirmation at the current position suspends the order
      ("当前位置失去双向确认就挂起");
    * an unconfirmed next planned angle also holds the order until a
      supplementary reading restores it;
    * after a re-classification the remaining course follows the latest stable
      segment continuously reachable from the current position, so a next step
      that jumps out of that segment also holds the order;
    * once every planned angle has been walked the order is completed.
    """
    if not readings and not overrides:
        if angles:
            return "pending", 0, "no_readings"
    if position >= 0:
        current = verdict(position, readings, overrides, anchors)
        if not current["confirmed"]:
            return "suspended", position, "current_unconfirmed"
    target = position + 1
    if target >= len(angles):
        return "completed", None, "course_end"
    ahead = verdict(target, readings, overrides, anchors)
    if not ahead["confirmed"]:
        return "suspended", target, ahead["reason"]
    if position >= 0:
        current = verdict(position, readings, overrides, anchors)
        if current["mode"] != ahead["mode"]:
            return "suspended", target, "segment_discontinuity"
    return "running", None, "confirmed"

def step_verdicts(angles, readings, overrides, pattern):
    """The per-angle live verdicts used by the read-back and by advancement."""
    anchors = mode_anchors(pattern)
    outcomes = []
    for index in range(len(angles)):
        outcome = verdict(index, readings, overrides, anchors)
        outcome["angle"] = float(angles[index])
        outcomes.append(outcome)
    return outcomes
