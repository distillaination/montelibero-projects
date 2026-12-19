"""Visit boundaries and per-user banner preferences, keyed by local UUID."""
from uuid import uuid4

from ...application import banners as rules


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS banner_visits(
            user_id TEXT PRIMARY KEY, visit TEXT NOT NULL, since REAL, through_seq INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS banner_dismissals(
            user_id TEXT NOT NULL, kind TEXT NOT NULL, visit TEXT,
            PRIMARY KEY(user_id,kind)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS banner_preview(
            user_id TEXT NOT NULL, kind TEXT NOT NULL, mode TEXT NOT NULL,
            PRIMARY KEY(user_id,kind)) WITHOUT ROWID;
    """)


def uid(db, actor):
    return db.execute('SELECT user_id FROM local_users WHERE account=?', (actor,)).fetchone()[0]


def arrive(db, actor, now):
    user = uid(db, actor)
    row = db.execute('SELECT last FROM visits WHERE account=?', (actor,)).fetchone()
    previous = row[0] if row else None
    if previous is not None and now - previous < rules.IDLE:
        if db.execute('SELECT 1 FROM banner_visits WHERE user_id=?', (user,)).fetchone():
            return
        previous = None
    db.execute("""INSERT OR REPLACE INTO banner_visits VALUES(?,?,?,
        (SELECT coalesce(max(rowid),0) FROM events))""", (user, uuid4().hex, previous))
    db.execute('DELETE FROM banner_dismissals WHERE user_id=? AND visit IS NOT NULL', (user,))


def modes(db, user):
    result = dict.fromkeys(rules.KINDS, 'auto')
    result.update(db.execute('SELECT kind,mode FROM banner_preview WHERE user_id=?', (user,)))
    return result


def preview(db, actor, admin, values):
    rules.check_modes(actor, admin, values)
    user = uid(db, actor)
    db.execute('DELETE FROM banner_preview WHERE user_id=?', (user,))
    db.executemany('INSERT INTO banner_preview VALUES(?,?,?)',
                   [(user, kind, mode) for kind, mode in values.items() if mode != 'auto'])


def dismiss(db, actor, admin, payload):
    user = uid(db, actor)
    current = db.execute('SELECT visit FROM banner_visits WHERE user_id=?', (user,)).fetchone()[0]
    kind, permanent = payload.get('kind'), payload.get('permanent')
    mode = modes(db, user).get(kind) if actor == admin and isinstance(kind, str) else 'auto'
    rules.check_dismiss(kind, permanent, payload.get('visit'), current, mode)
    db.execute("""INSERT INTO banner_dismissals VALUES(?,?,?)
        ON CONFLICT(user_id,kind) DO UPDATE SET visit=excluded.visit
        WHERE banner_dismissals.visit IS NOT NULL""", (user, kind, None if permanent else current))


def read(db, actor, admin, missing_name, subscribed):
    user = uid(db, actor)
    visit, since, end = db.execute(
        'SELECT visit,since,through_seq FROM banner_visits WHERE user_id=?', (user,)).fetchone()
    hidden = {r[0] for r in db.execute("""SELECT kind FROM banner_dismissals
        WHERE user_id=? AND (visit IS NULL OR visit=?)""", (user, visit))}
    overrides = modes(db, user) if actor == admin else {}
    changes = []
    if since is not None:
        rows = db.execute("""
            SELECT e.action,e.idea,count(*) FROM events e JOIN ideas i ON i.id=e.idea
            WHERE e.rowid<=? AND e.at>? AND e.account<>? AND (
                e.action='create' OR
                (e.action='note' AND (i.author=? OR EXISTS(
                    SELECT 1 FROM people WHERE idea=e.idea AND person=?))) OR
                (e.action='join' AND i.author=?))
            GROUP BY e.action,e.idea ORDER BY max(e.rowid) DESC""",
            (end, since, actor, actor, actor, actor))
        changes = [dict(action=a,id=i,count=n) for a,i,n in rows]
    return dict(visit=visit, items=rules.select(changes, missing_name, subscribed, hidden, overrides))
