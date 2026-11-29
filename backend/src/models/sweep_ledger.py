import math

from psycopg.types.json import Jsonb


def append(conn, order_id, actor_id, kind, angle_index=None, direction=None, reading=None, mode=None, note=None):
    """Post one event. Its identity value is the ledger order used for replay."""
    return conn.execute(
        """INSERT INTO sweep_ledger(order_id,actor_id,kind,angle_index,direction,reading,mode,note)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, created_at""",
        (order_id, actor_id, kind, angle_index, direction,
         Jsonb(reading) if reading is not None else None, mode, note),
    ).fetchone()


def events(conn, order_id):
    return conn.execute(
        """SELECT id AS ledger_id, kind, angle_index, direction, reading, mode, note, actor_id, created_at
        FROM sweep_ledger WHERE order_id=%s ORDER BY id""", (order_id,),
    ).fetchall()
