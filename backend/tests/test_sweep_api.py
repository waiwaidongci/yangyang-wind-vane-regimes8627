"""API suite: issue an order against an approved map, post readings, advance.

The services talk to a psycopg pool and Redis.  For a self-contained test the
storage models are swapped for a tiny in-memory ledger with the same shape,
while schemas, routes, replay and gating stay the real application code.
"""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient


def _now():
    return datetime.now(timezone.utc)


class MemoryStore:
    def __init__(self):
        self.orders = {}
        self.ledger = {}
        self.next_ledger = 1

    def add_order(self, order_id, name, pattern_run_id, angles, neighbors, approved, created_by):
        order_id = str(order_id)
        self.orders[order_id] = {
            "id": order_id, "name": name, "pattern_run_id": pattern_run_id,
            "angles": angles, "neighbors": neighbors, "approved": approved,
            "created_by": created_by, "created_at": _now(),
        }

    def add_events(self, order_id, *events):
        order_id = str(order_id)
        for event in events:
            row = {"ledger_id": self.next_ledger, "order_id": order_id, "note": None,
                   "actor_id": None, "created_at": _now(), **event}
            self.ledger.setdefault(order_id, []).append(row)
            self.next_ledger += 1


@pytest.fixture()
def store():
    return MemoryStore()


@pytest.fixture()
def client(store, monkeypatch):
    from contextlib import contextmanager

    from src import database
    from src.app import app
    from src.models import audit, sweep_ledger, sweep_orders
    from src.principal import current_user

    @contextmanager
    def connection():
        yield store

    monkeypatch.setattr(database.pool, "connection", connection)

    def insert(conn, data, approved, actor_id):
        oid = "22222222-2222-2222-2222-222222222222"
        store.add_order(oid, data.name, data.pattern_run_id, list(data.angles),
                        data.neighbors, approved, actor_id)
        return {key: store.orders[oid][key] for key in
                ("id", "name", "pattern_run_id", "angles", "neighbors", "created_by", "created_at")}, True

    def retrieve(conn, order_id, lock=False):
        return store.orders.get(str(order_id))

    def latest(conn, limit, offset):
        rows = sorted(store.orders.values(), key=lambda row: row["created_at"], reverse=True)
        return [dict(row) for row in rows[offset:offset + limit]]

    monkeypatch.setattr(sweep_orders, "insert", insert)
    monkeypatch.setattr(sweep_orders, "retrieve", retrieve)
    monkeypatch.setattr(sweep_orders, "latest", latest)

    def append(conn, order_id, actor_id, kind, angle_index=None, direction=None,
               reading=None, mode=None, note=None):
        row = {"kind": kind, "angle_index": angle_index, "direction": direction,
               "reading": reading, "mode": mode, "note": note, "actor_id": actor_id}
        store.add_events(order_id, row)
        posted = store.ledger[str(order_id)][-1]
        return {"id": posted["ledger_id"], "created_at": posted["created_at"]}

    def events(conn, order_id):
        return list(store.ledger.get(str(order_id), []))

    monkeypatch.setattr(sweep_ledger, "append", append)
    monkeypatch.setattr(sweep_ledger, "events", events)
    monkeypatch.setattr(audit, "record", lambda *args, **kwargs: None)

    # The quota helper is imported by name in the routes: patch it there.
    from src.routes import sweeps
    monkeypatch.setattr(sweeps, "write_allowed", lambda *args, **kwargs: True)

    def analyst():
        return {"id": "00000000-0000-0000-0000-000000000001", "username": "analyst", "role": "analyst"}

    def collect(dependant, seen):
        for dependency in dependant.dependencies:
            if dependency.call is not current_user and dependency.call not in seen:
                seen.add(dependency.call)
            collect(dependency, seen)

    checks = set()
    for route in app.routes:
        if getattr(route, "dependant", None) is not None:
            collect(route.dependant, checks)
    for check in checks:
        app.dependency_overrides[check] = analyst
    app.dependency_overrides[current_user] = analyst

    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def approved_map():
    return {
        "run_id": "33333333-3333-3333-3333-333333333333",
        "dataset_sha256": "b" * 64,
        "handoff": {"metric": "graph_agreement", "operator": ">=", "threshold": 0.81,
                    "observed": 0.998, "eligible": True,
                    "action": "release_vane_flow_modes",
                    "fallback_action": "repeat_interleaved_wind_sweeps", "review_ids": []},
        "mode_catalog": [
            {"mode": "low-pressure-radius", "sweep_points": 91, "representative_sweep_id": "x",
             "median_pressure_radius": 0.42},
            {"mode": "high-pressure-radius", "sweep_points": 89, "representative_sweep_id": "y",
             "median_pressure_radius": 1.21},
        ],
        "review": {"verdict": "approve", "note": "meets graph agreement", "reviewer": "reviewer",
                   "created_at": "2026-11-29T00:00:00+00:00"},
    }


ORDER = "22222222-2222-2222-2222-222222222222"


def seed_order(store):
    store.add_order(ORDER, "V11-trial-01", approved_map()["run_id"],
                    [-6.0, -4.0, -2.0, 0.0], 8, approved_map(),
                    "00000000-0000-0000-0000-000000000001")


def post_reading(client, index, direction, lead):
    return client.post(f"/api/sweep-orders/{ORDER}/readings", json={
        "angle_index": index, "direction": direction,
        "reading": {"lead_cp": lead, "trail_cp": 0.0, "incidence_deg": 0.0}})


def test_issue_creates_order(client, store, monkeypatch):
    from src.services import sweep_orders as service
    monkeypatch.setattr(service, "_approved_map", lambda conn, pattern: approved_map())
    response = client.post("/api/sweep-orders", json={
        "name": "V11-trial-03", "pattern_run_id": approved_map()["run_id"],
        "angles": [-6, -4, -2, 0], "neighbors": 8})
    assert response.status_code == 201, response.text
    assert response.json()["angles"] == [-6.0, -4.0, -2.0, 0.0]
    assert list(store.orders) == [ORDER]


def test_issue_rejects_unapproved_map(client, store, monkeypatch):
    from src.services import sweep_orders as service

    def missing(conn, pattern):
        from src.errors import Problem
        raise Problem(404, "run_missing", "Approved run was not found.")

    monkeypatch.setattr(service, "_approved_map", missing)
    response = client.post("/api/sweep-orders", json={
        "name": "V11-trial-04", "pattern_run_id": "44444444-4444-4444-4444-444444444444",
        "angles": [-6, -4]})
    assert response.status_code == 404 and response.json()["code"] == "run_missing"


def test_full_walk_and_read_back(client, store):
    seed_order(store)
    for index in range(4):
        for direction in ("up", "down"):
            assert post_reading(client, index, direction, 0.4).status_code == 201
    for _ in range(4):
        assert client.post(f"/api/sweep-orders/{ORDER}/advance", json={}).status_code == 201
    body = client.get(f"/api/sweep-orders/{ORDER}").json()
    assert body["state"] == "completed"
    assert [step["angle"] for step in body["steps"]] == [-6.0, -4.0, -2.0, 0.0]
    step = body["steps"][0]
    assert step["up"]["reading"]["lead_cp"] == 0.4
    assert step["down"]["reading"]["lead_cp"] == 0.4
    assert step["pattern"]["run_id"] == approved_map()["run_id"]
    assert step["pattern"]["dataset_sha256"] == "b" * 64


def test_unconfirmed_angle_suspends_and_supplementary_resumes(client, store):
    seed_order(store)
    post_reading(client, 0, "up", 0.4)
    post_reading(client, 0, "down", 1.2)
    advance = client.post(f"/api/sweep-orders/{ORDER}/advance", json={})
    assert advance.status_code == 409
    assert advance.json()["code"] in {"order_suspended", "not_confirmed"}
    post_reading(client, 0, "down", 0.4)
    assert client.post(f"/api/sweep-orders/{ORDER}/advance", json={}).status_code == 201


def test_reclassify_rejects_unknown_mode(client, store):
    seed_order(store)
    ok = client.post(f"/api/sweep-orders/{ORDER}/reclassify", json={
        "angle_index": 0, "mode": "high-pressure-radius", "note": "boundary case review"})
    assert ok.status_code == 201, ok.text
    bad = client.post(f"/api/sweep-orders/{ORDER}/reclassify", json={
        "angle_index": 0, "mode": "turbulent", "note": "not an approved mode"})
    assert bad.status_code == 422 and bad.json()["code"] == "unknown_mode"


def test_expected_position_guard(client, store):
    seed_order(store)
    post_reading(client, 0, "up", 0.4)
    post_reading(client, 0, "down", 0.4)
    first = client.post(f"/api/sweep-orders/{ORDER}/advance", json={"expected_position": -1})
    assert first.status_code == 201, first.text
    stale = client.post(f"/api/sweep-orders/{ORDER}/advance", json={"expected_position": -1})
    assert stale.status_code == 409 and stale.json()["code"] == "position_changed"
