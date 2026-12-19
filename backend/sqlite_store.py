"""SQLite persistence and read models for the public and administrative views."""
import json
import sqlite3
import time
from contextlib import closing

from . import consent, settings
from .domain import Card

def init():
    with closing(sqlite3.connect(settings.DB)) as db:
        consent.init(db)
        db.executescript("""
        CREATE TABLE IF NOT EXISTS ideas(id INTEGER PRIMARY KEY, author TEXT,
            body TEXT, benefit TEXT, created INTEGER, UNIQUE(author,body));
        CREATE TABLE IF NOT EXISTS people(idea INTEGER REFERENCES ideas(id),
            person TEXT, PRIMARY KEY(idea,person));
        CREATE TABLE IF NOT EXISTS notes(idea INTEGER REFERENCES ideas(id),
            author TEXT, body TEXT, created INTEGER, UNIQUE(idea,author,body));
        CREATE TABLE IF NOT EXISTS retired(id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS visits(account TEXT PRIMARY KEY, first REAL, last REAL);
        CREATE TABLE IF NOT EXISTS events(account TEXT, action TEXT, idea INTEGER, at REAL);
        CREATE INDEX IF NOT EXISTS events_by_user ON events(account,at);
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS migrations(key TEXT PRIMARY KEY);
        INSERT INTO events SELECT author,'create',id,created FROM ideas
            WHERE NOT EXISTS(SELECT 1 FROM migrations WHERE key='events');
        INSERT INTO events SELECT author,'note',idea,created FROM notes
            WHERE NOT EXISTS(SELECT 1 FROM migrations WHERE key='events');
        INSERT INTO migrations VALUES('events') ON CONFLICT DO NOTHING;
        COMMIT;
        CREATE TABLE IF NOT EXISTS reviewed(idea INTEGER PRIMARY KEY, version REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS activity(idea INTEGER PRIMARY KEY, updated REAL NOT NULL);
        INSERT OR IGNORE INTO activity(idea,updated)
            SELECT i.id, max(i.created, coalesce(max(n.created),0))
            FROM ideas i LEFT JOIN notes n ON n.idea=i.id GROUP BY i.id;
        """)

def display_names():
    try:
        names={n['id']:n['n'].strip() for n in json.loads(settings.GRAPH.read_bytes())['nodes'] if n.get('n')}
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        names={}
    def name(a):
        return names.get(a) or a[:5]+'…'+a[-4:]
    return name

def listing(db,user):
    name=display_names()
    people={}
    for i,a in db.execute('SELECT idea,person FROM people ORDER BY rowid'):
        people.setdefault(i,[]).append(a)
    notes={}
    for i,a,b,t in db.execute('SELECT idea,author,body,created FROM notes ORDER BY rowid'):
        notes.setdefault(i,[]).append(dict(author=name(a),body=b,created=t))
    return dict(telegramKnown=telegram_known(user),notifyAllowed=consent.active(db,user),admin=user==settings.ADMIN,me=name(user) if user else None,ideas=[
        dict(id=i,author=name(a),body=b,benefit=h,created=t,updated=updated,
             notes=notes.get(i,[]),canDelete=Card(a, i in notes, any(person != a for person in people.get(i, []))).can_delete(user),
             people=list(map(name,people.get(i,[]))),joined=user in people.get(i,[]))
        for i,a,b,h,t,updated in db.execute('''SELECT i.*,a.updated FROM ideas i
            JOIN activity a ON a.idea=i.id ORDER BY a.updated DESC,i.id DESC''')])

def snapshot(filename,lifetime):
    p=settings.CONTACT_DIR/filename
    try:
        if time.time()-p.stat().st_mtime<lifetime:
            result=json.loads(p.read_bytes())
            if isinstance(result,dict):return result
    except (OSError,ValueError):
        pass
    return {}

def telegram_known(user):
    if not user:return None
    if snapshot('public.json',86400).get(user):return True
    # Until the first registry check, suppress the invitation.
    return snapshot('known.json',180).get(user)

def dashboard(db):
    result=listing(db,settings.ADMIN)
    versions=dict(db.execute('SELECT idea,version FROM reviewed'))
    for item in result['ideas']:
        item['reviewed']=versions.get(item['id'])==item['updated']
    name=display_names()
    users={}
    def profile(account):
        if account not in users:
            users[account]=dict(name=name(account),address=account[:5]+'…'+account[-4:],
                                first=None,last=None,ideas=0,notes=0,joined=0,actions=[])
        return users[account]
    for account,first,last in db.execute('SELECT * FROM visits'):
        profile(account).update(first=first,last=last)
    # Live totals include pre-migration records. Only reconstruct dated actions.
    for account,kind in db.execute('''
            SELECT author,'ideas' FROM ideas
            UNION ALL SELECT author,'notes' FROM notes
            UNION ALL SELECT person,'joined' FROM people'''):
        profile(account)[kind]+=1
    for account,kind,i,at in db.execute('SELECT * FROM events ORDER BY at DESC,rowid DESC'):
        profile(account)['actions'].append(dict(kind=kind,id=i,at=at))
    public=snapshot('public.json',86400)
    contacts=snapshot('contacts.json',180)
    allowed=dict(db.execute('SELECT account,nick FROM notify_permissions'))
    for a,u in users.items():
        u['self']=a==settings.ADMIN
        rec=contacts.get(a,{}) if a==settings.ADMIN else {}
        u['notifyAllowed']=a in allowed
        u['telegram']=allowed.get(a) or rec.get('nick') or public.get(a)
        u['dialog']=True if a in allowed else rec.get('dialog')
    result['users']=sorted(users.values(),key=lambda u:max(u['last'] or 0,
        u['actions'][0]['at'] if u['actions'] else 0),reverse=True)
    return result


class SQLiteCards:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def card(self, key: int) -> Card | None:
        row = self.db.execute("""
            SELECT author, EXISTS(SELECT 1 FROM notes WHERE idea=i.id),
                   EXISTS(SELECT 1 FROM people WHERE idea=i.id AND person<>i.author)
            FROM ideas i WHERE id=?""", (key,)).fetchone()
        return Card(row[0], bool(row[1]), bool(row[2])) if row else None

    def recent(self, actor: str, kind: str, since: float) -> int:
        table = {'create': 'ideas', 'note': 'notes'}[kind]
        return self.db.execute(f'SELECT count(*) FROM {table} WHERE author=? AND created>?',
                               (actor, since)).fetchone()[0]

    def create(self, actor: str, body: str, benefit: str, at: int) -> int | None:
        # Keep retired IDs unavailable to stale browser tabs.
        result = self.db.execute("""
            INSERT OR IGNORE INTO ideas(id,author,body,benefit,created)
            SELECT max(coalesce((SELECT max(id) FROM ideas),0),
                       coalesce((SELECT max(id) FROM retired),0))+1,?,?,?,?""",
            (actor, body, benefit, at))
        return result.lastrowid if result.rowcount else None

    def note(self, key: int, actor: str, body: str, at: int) -> bool:
        return bool(self.db.execute('INSERT OR IGNORE INTO notes VALUES(?,?,?,?)',
                                    (key, actor, body, at)).rowcount)

    def participate(self, key: int, actor: str, join: bool) -> bool:
        sql = ('INSERT OR IGNORE INTO people VALUES(?,?)' if join else
               'DELETE FROM people WHERE idea=? AND person=?')
        return bool(self.db.execute(sql, (key, actor)).rowcount)

    def delete(self, key: int) -> None:
        self.db.execute('INSERT INTO retired VALUES(?)', (key,))
        for table in ('people', 'reviewed', 'activity'):
            self.db.execute(f'DELETE FROM {table} WHERE idea=?', (key,))
        self.db.execute('DELETE FROM ideas WHERE id=?', (key,))

    def record(self, actor: str, action: str, key: int, at: float) -> None:
        if action != 'delete':
            self.db.execute('INSERT OR REPLACE INTO activity(idea,updated) VALUES(?,?)', (key, at))
        self.db.execute('INSERT INTO events VALUES(?,?,?,?)', (actor, action, key, at))

    def version(self, key: int) -> float | None:
        row = self.db.execute('SELECT updated FROM activity WHERE idea=?', (key,)).fetchone()
        return row[0] if row else None

    def mark(self, key: int, version: float, reviewed: bool) -> None:
        if reviewed:
            self.db.execute('INSERT OR REPLACE INTO reviewed VALUES(?,?)', (key, version))
        else:
            self.db.execute('DELETE FROM reviewed WHERE idea=?', (key,))


class SQLiteViews:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def visit(self, actor: str, at: float) -> None:
        self.db.execute('''INSERT INTO visits VALUES(?,?,?) ON CONFLICT(account)
                           DO UPDATE SET last=excluded.last''', (actor, at, at))

    def listing(self, actor: str) -> dict:
        return listing(self.db, actor)

    def dashboard(self) -> dict:
        return dashboard(self.db)


class SQLiteNotifications:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def issue(self, actor: str) -> dict:
        return consent.issue(self.db, actor)

    def revoke(self, actor: str) -> None:
        consent.revoke(self.db, actor)

    def status(self, actor: str) -> dict:
        return dict(allowed=consent.active(self.db, actor), telegramKnown=telegram_known(actor))
