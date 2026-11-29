"""Issue and drive incidence-angle trial sweep orders against an approved map.

All writes append to the ledger inside one locked transaction, so review
re-classifications and advancement racing resolve by ledger posting order
("以落账先后为准").  Derived state is always recomputed by replaying that
ledger in ``id`` order; nothing is cached, which keeps reads consistent.
"""
import logging

from src.database import pool
from src.domain import sweep
from src.enums import RunState, SweepState, Verdict
from src.errors import Problem
from src.models import audit, reviews, runs, sweep_ledger, sweep_orders
from src.schemas.sweeps import OrderInput


logger = logging.getLogger(__name__)


def _approved_map(conn, pattern_run_id):
    """The exact approved flow-mode map a new order is issued against."""
    run = runs.retrieve(conn, pattern_run_id)
    if run is None:
        raise Problem(404, "run_missing", "Approved run was not found.")
    review = reviews.retrieve(conn, pattern_run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "pattern_not_approved", "The flow-mode map needs reviewer approval.")
    if run["state"] != RunState.SUCCEEDED or run["report"] is None:
        raise Problem(409, "pattern_not_ready", "The approved run has no completed report.")
    report = run["report"]
    if not report["handoff"]["eligible"]:
        raise Problem(409, "pattern_gate_not_met", "The approved run did not meet the handoff rule.")
    return {
        "run_id": str(run["id"]),
        "dataset_sha256": report["dataset_sha256"],
        "handoff": report["handoff"],
        "mode_catalog": report["diagnostics"]["mode_catalog"],
        "review": {
            "verdict": review["verdict"],
            "note": review["note"],
            "reviewer": review["reviewer"],
            "created_at": review["created_at"].isoformat(),
        },
    }


def create(data: OrderInput, actor_id):
    try:
        angles = sweep.validate_plan(data.angles)
    except ValueError as error:
        raise Problem(422, "invalid_angles", str(error)) from None
    with pool.connection() as conn:
        approved = _approved_map(conn, data.pattern_run_id)
        item, created = sweep_orders.insert(conn, data.model_copy(update={"angles": angles}), approved, actor_id)
        if not created:
            existing = sweep_orders.retrieve(conn, item["id"])
            if (existing["pattern_run_id"] != data.pattern_run_id
                    or existing["angles"] != angles
                    or existing["neighbors"] != data.neighbors):
                raise Problem(409, "order_name_conflict", "That name already identifies a different order.")
        else:
            audit.record(conn, actor_id, "sweep.order.issued", item["id"],
                         {"pattern_run_id": str(data.pattern_run_id), "angles": len(angles)})
    return item


def _anchor_names(order):
    return {str(name) for name, _ in sweep.mode_anchors(order["approved"])}


def _snapshot(order, state):
    return {
        "order_id": order["id"],
        "name": order["name"],
        "pattern_run_id": order["pattern_run_id"],
        "approved": order["approved"],
        "angles": order["angles"],
        "neighbors": order["neighbors"],
        "position": state["position"],
        "state": state["state"],
        "blocked_at": state["blocked_at"],
        "reason": state["reason"],
        "segments": state["segments"],
        "evidence": state["evidence"],
        "steps": state["steps"],
    }


def detail(order_id):
    with pool.connection() as conn:
        order = sweep_orders.retrieve(conn, order_id)
        if order is None:
            raise Problem(404, "order_missing", "Sweep order was not found.")
        events, readings, overrides = _live(conn, order)
    try:
        state = sweep.replay(order["angles"], events, order["approved"], order["neighbors"])
    except ValueError as error:
        raise Problem(409, "order_state_unresolvable", str(error)) from None
    snapshot = _snapshot(order, state)
    snapshot["verdicts"] = sweep.step_verdicts(order["angles"], readings, overrides, order["approved"])
    snapshot["ledger"] = [_ledger_row(event) for event in events]
    return snapshot


def _readings(events):
    readings = {}
    for event in events:
        if event["kind"] == "reading":
            readings[(int(event["angle_index"]), event["direction"])] = event["reading"]
    return readings


def _overrides(events):
    overrides = {}
    for event in events:
        if event["kind"] == "reclassify":
            overrides[int(event["angle_index"])] = event["mode"]
    return overrides


def _live(conn, order):
    """The live readings and re-classifications currently in force."""
    events = sweep_ledger.events(conn, order["id"])
    readings = _readings(events)
    overrides = _overrides(events)
    try:
        sweep.mode_anchors(order["approved"])
    except ValueError as error:
        raise Problem(409, "pattern_malformed", str(error)) from None
    return events, readings, overrides


def _ledger_row(event):
    return {
        "ledger_id": event["ledger_id"],
        "kind": event["kind"],
        "angle_index": event["angle_index"],
        "direction": event["direction"],
        "reading": event["reading"],
        "mode": event["mode"],
        "note": event["note"],
        "posted_at": event["created_at"].isoformat(),
    }


def _locked(conn, order_id):
    order = sweep_orders.retrieve(conn, order_id, lock=True)
    if order is None:
        raise Problem(404, "order_missing", "Sweep order was not found.")
    return order


def record_reading(order_id, data, actor_id):
    """Post a reading (first measurement or late re-test) at one angle+direction.

    The same angle+direction is replaced by the newest posted reading during
    replay, which is how late re-tests supersede earlier ones.
    """
    with pool.connection() as conn:
        order = _locked(conn, order_id)
        if not 0 <= data.angle_index < len(order["angles"]):
            raise Problem(422, "angle_out_of_course", "The reading refers to an angle outside the order.")
        if data.direction.value not in sweep.DIRECTIONS:
            raise Problem(422, "invalid_direction", "The sweep direction must be up or down.")
        row = sweep_ledger.append(
            conn, order_id, actor_id, "reading",
            angle_index=data.angle_index, direction=data.direction.value,
            reading=data.reading.model_dump(),
        )
        audit.record(conn, actor_id, "sweep.reading.posted", order_id,
                     {"angle_index": data.angle_index, "direction": data.direction.value})
    return {"ledger_id": row["id"], "posted_at": row["created_at"].isoformat()}


def reclassify(order_id, data, actor_id):
    """Post a reviewer re-classification of one angle's flow mode."""
    with pool.connection() as conn:
        order = _locked(conn, order_id)
        if not 0 <= data.angle_index < len(order["angles"]):
            raise Problem(422, "angle_out_of_course", "The re-classification refers to an angle outside the order.")
        try:
            names = _anchor_names(order)
        except ValueError as error:
            raise Problem(409, "pattern_malformed", str(error)) from None
        if data.mode not in names:
            raise Problem(422, "unknown_mode", "Use one of the approved flow-mode names.")
        row = sweep_ledger.append(
            conn, order_id, actor_id, "reclassify",
            angle_index=data.angle_index, mode=data.mode, note=data.note,
        )
        audit.record(conn, actor_id, "sweep.reclassified", order_id,
                     {"angle_index": data.angle_index, "mode": data.mode})
    return {"ledger_id": row["id"], "posted_at": row["created_at"].isoformat()}


def advance(order_id, data, actor_id):
    """Walk the next planned angle, or hold the order when it is not confirmed."""
    with pool.connection() as conn:
        order = _locked(conn, order_id)
        events, readings, overrides = _live(conn, order)
        try:
            state = sweep.replay(order["angles"], events, order["approved"], order["neighbors"])
        except ValueError as error:
            raise Problem(409, "order_state_unresolvable", str(error)) from None
        if data.expected_position is not None and data.expected_position != state["position"]:
            raise Problem(409, "position_changed", "Another post changed the order position; re-read and retry.")
        if state["state"] == SweepState.COMPLETED:
            raise Problem(409, "order_completed", "Every planned angle has been walked.")
        if state["state"] == SweepState.SUSPENDED:
            raise Problem(409, "order_suspended", f"The order is held at {state['blocked_at']} ({state['reason']}).")
        target = state["position"] + 1
        anchors = sweep.mode_anchors(order["approved"])
        outcome = sweep.verdict(target, readings, overrides, anchors)
        if not outcome["confirmed"]:
            raise Problem(409, "not_confirmed", f"Angle {target} is not bidirectionally confirmed.")
        if state["position"] >= 0:
            current = sweep.verdict(state["position"], readings, overrides, anchors)
            if current["mode"] != outcome["mode"]:
                raise Problem(409, "segment_break", "The next angle leaves the current stable segment.")
        row = sweep_ledger.append(conn, order_id, actor_id, "advance")
        audit.record(conn, actor_id, "sweep.advanced", order_id, {"angle_index": target})
    return {"ledger_id": row["id"], "angle_index": target}


def list_orders(limit, offset):
    with pool.connection() as conn:
        return sweep_orders.latest(conn, limit, offset)
