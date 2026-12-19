"""Operational metadata only. Never copy payloads, user identifiers or exception text."""
import time
from uuid import UUID

DAY = 86400
RETENTION = 30 * DAY
_workers = {}


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS delivery_trace(
            seq INTEGER PRIMARY KEY, at REAL NOT NULL, subscriber TEXT NOT NULL,
            delivery_id TEXT NOT NULL, kind TEXT NOT NULL, event_id TEXT,
            correlation_id TEXT, causation_id TEXT, state TEXT NOT NULL,
            attempt INTEGER NOT NULL, error_type TEXT, elapsed_ms REAL);
        CREATE INDEX IF NOT EXISTS trace_chain ON delivery_trace(correlation_id,seq);
        CREATE INDEX IF NOT EXISTS trace_delivery ON delivery_trace(delivery_id,seq);
        CREATE INDEX IF NOT EXISTS trace_time ON delivery_trace(at);
    """)
    with db:
        prune(db, time.time())


def prune(db, now):
    db.execute("""DELETE FROM delivery_trace WHERE at < ?
        AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.delivery_id=delivery_trace.delivery_id)
        AND NOT EXISTS (SELECT 1 FROM dead_letters d WHERE d.delivery_id=delivery_trace.delivery_id)""",
        (now - RETENTION,))


def queued(db, subscriber, delivery_id, kind, event):
    now = time.time()
    db.execute("""INSERT INTO delivery_trace
        (at,subscriber,delivery_id,kind,event_id,correlation_id,causation_id,state,attempt)
        VALUES(?,?,?,?,?,?,?,'queued',0)""",
        (now, subscriber, delivery_id, kind, str(event.event_id), str(event.correlation_id),
         str(event.causation_id) if event.causation_id else None))
    prune(db, now)


def transition(db, delivery_id, state, attempt, error_type=None, elapsed_ms=None):
    # Older queues may predate tracing. Their live counts are still available.
    db.execute("""INSERT INTO delivery_trace
        (at,subscriber,delivery_id,kind,event_id,correlation_id,causation_id,state,attempt,error_type,elapsed_ms)
        SELECT ?,subscriber,delivery_id,kind,event_id,correlation_id,causation_id,?,?,?,?
        FROM delivery_trace WHERE delivery_id=? ORDER BY seq DESC LIMIT 1""",
        (time.time(), state, attempt, error_type, elapsed_ms, delivery_id))


def heartbeat(name):
    _workers[name] = time.monotonic()


def snapshot(db, correlation_id=None):
    now = time.time()
    queues = {}

    def queue(name):
        last = _workers.get(name)
        return queues.setdefault(name, dict(subscriber=name, pending=0, retrying=0, dead=0,
            oldest_seconds=None, delivered=0, failures=0, duplicates=0, avg_ms=None,
            heartbeat_seconds=None if last is None else int(time.monotonic() - last)))

    for name in _workers.copy():
        queue(name)
    for name, count, retrying, oldest in db.execute("""
        SELECT o.subscriber,count(*),sum(o.attempts>0),min((
            SELECT t.at FROM delivery_trace t WHERE t.delivery_id=o.delivery_id
            AND t.state IN ('queued','requeued') ORDER BY t.seq DESC LIMIT 1))
        FROM outbox o GROUP BY o.subscriber"""):
        queue(name).update(pending=count, retrying=retrying,
                           oldest_seconds=None if oldest is None else max(0, int(now-oldest)))
    for name, count in db.execute('SELECT subscriber,count(*) FROM dead_letters GROUP BY subscriber'):
        queue(name)['dead'] = count
    for name, done, failed, duplicates, avg in db.execute("""
        SELECT subscriber,sum(state='delivered'),sum(state IN ('retry','dead')),
               sum(state='duplicate'),avg(CASE WHEN state='delivered' THEN elapsed_ms END)
        FROM delivery_trace WHERE at>=? GROUP BY subscriber""", (now-DAY,)):
        queue(name).update(delivered=done, failures=failed, duplicates=duplicates,
                           avg_ms=None if avg is None else round(avg, 2))

    def rows(sql, args=()):
        cursor = db.execute(sql, args)
        keys = [field[0] for field in cursor.description]
        return [dict(zip(keys, row)) for row in cursor]

    columns = ('at,subscriber,delivery_id,kind,event_id,correlation_id,causation_id,'
               'state,attempt,error_type,elapsed_ms')
    if correlation_id is not None:
        chain = str(UUID(correlation_id))
        trace = rows(f'SELECT {columns} FROM delivery_trace WHERE correlation_id=? '
                     'AND at>=? ORDER BY seq LIMIT 501', (chain, now-RETENTION))
    else:
        trace = rows(f'SELECT {columns} FROM delivery_trace WHERE at>=? ORDER BY seq DESC LIMIT 50',
                     (now-RETENTION,))
    dead = rows("""SELECT d.delivery_id,d.subscriber,d.kind,d.attempts,d.failed_at,d.error_type,
        (SELECT correlation_id FROM delivery_trace t WHERE t.delivery_id=d.delivery_id
         ORDER BY seq DESC LIMIT 1) AS correlation_id
        FROM dead_letters d ORDER BY d.failed_at DESC LIMIT 50""")
    return dict(at=now, queues=[queues[k] for k in sorted(queues)], dead=dead,
                trace=trace[:500], truncated=len(trace)>500)
