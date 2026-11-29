from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, name, pattern_run_id, angles, neighbors, created_by, created_at"


def insert(conn, data, approved, actor_id):
    created = conn.execute(
        f"""INSERT INTO sweep_orders(id,name,pattern_run_id,angles,neighbors,approved,created_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(name) DO NOTHING RETURNING {SUMMARY}""",
        (uuid4(), data.name, data.pattern_run_id, Jsonb(data.angles), data.neighbors,
         Jsonb(approved), actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM sweep_orders WHERE name=%s", (data.name,)).fetchone(), False


def retrieve(conn, order_id, lock=False):
    statement = "SELECT * FROM sweep_orders WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (order_id,)).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM sweep_orders ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()
