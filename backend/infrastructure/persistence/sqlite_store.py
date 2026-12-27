"""SQLite persistence and read models for the public and administrative views."""
import json
import logging
import threading
import uuid
from dataclasses import asdict
import sqlite3
import time
from contextlib import closing

from ... import settings, observability
from ...application.flow import Card, Path as ProjectPath
from ...application.users import identify
from . import users, banners
from ...application.ports import EventBus, EventHandler
from ...application.integration import PREFIX, IntegrationHandler
from ...contracts import IntegrationEvent
from ..integrations import consent
from ...domain.entities import (Link, Participation, Project, Proposal, User, may_change,
                                require_deletable)
from ...domain.events import (ParticipantJoined, ParticipantLeft, PhaseChanged, ProjectCreated,
                              ProjectDeleted, ProjectEvent, ProposalAdded, SourceLinked,
                              SourceUnlinked, TaskAttached, TaskDetached, message_scope)
from ...domain.exceptions import Conflict, Forbidden
from ...domain.value_objects import (Phase, ProjectDescription, ProjectId, StellarAddress,
                                     TaskId)


def can_delete(owner, actor, notes, people, linked):
    try:
        require_deletable(owner, actor, notes, any(person != owner for person in people), linked)
    except (Forbidden, Conflict):
        return False
    return True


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
        CREATE TABLE IF NOT EXISTS guest_visits(digest BLOB PRIMARY KEY, last REAL NOT NULL) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS guest_last ON guest_visits(last);
        CREATE TABLE IF NOT EXISTS visits(account TEXT PRIMARY KEY, first REAL, last REAL);
        CREATE TABLE IF NOT EXISTS outbox(
            seq INTEGER PRIMARY KEY, subscriber TEXT NOT NULL, delivery_id TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL, payload TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            retry_at REAL NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS outbox_fifo ON outbox(subscriber, seq);
        CREATE TABLE IF NOT EXISTS inbox(
            subscriber TEXT NOT NULL, event_id TEXT NOT NULL, processed_at REAL NOT NULL,
            PRIMARY KEY(subscriber, event_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS dead_letters(
            delivery_id TEXT PRIMARY KEY NOT NULL, subscriber TEXT NOT NULL, kind TEXT NOT NULL,
            payload TEXT NOT NULL, attempts INTEGER NOT NULL, failed_at REAL NOT NULL,
            error_type TEXT NOT NULL);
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
        CREATE TABLE IF NOT EXISTS project_versions(
            idea INTEGER PRIMARY KEY, version INTEGER NOT NULL CHECK(version > 0));
        INSERT OR IGNORE INTO project_versions(idea,version) SELECT id,1 FROM ideas;
        CREATE TABLE IF NOT EXISTS activity(idea INTEGER PRIMARY KEY, updated REAL NOT NULL);
        INSERT OR IGNORE INTO activity(idea,updated)
            SELECT i.id, max(i.created, coalesce(max(n.created),0))
            FROM ideas i LEFT JOIN notes n ON n.idea=i.id GROUP BY i.id;
        CREATE TABLE IF NOT EXISTS phases(idea INTEGER PRIMARY KEY, phase TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS links(target INTEGER NOT NULL, source INTEGER NOT NULL,
            added_by TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(target,source)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS links_by_source ON links(source);
        CREATE TABLE IF NOT EXISTS tasks(idea INTEGER NOT NULL, task INTEGER NOT NULL,
            added_by TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(idea,task)) WITHOUT ROWID;
        -- A release without these tables may have deleted cards.
        DELETE FROM phases WHERE idea NOT IN (SELECT id FROM ideas);
        DELETE FROM tasks WHERE idea NOT IN (SELECT id FROM ideas);
        DELETE FROM links WHERE target NOT IN (SELECT id FROM ideas)
            OR source NOT IN (SELECT id FROM ideas);
        """)
        with db:
            db.execute('INSERT OR IGNORE INTO phases SELECT id,? FROM ideas', (Phase().value,))

        db.executescript("""
        CREATE TABLE IF NOT EXISTS project_cards(
            id INTEGER PRIMARY KEY, author TEXT NOT NULL, body TEXT NOT NULL,
            benefit TEXT, created INTEGER, updated REAL NOT NULL, version INTEGER NOT NULL,
            members_json TEXT NOT NULL, notes_json TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS cards_by_activity ON project_cards(updated DESC,id DESC);
        CREATE TABLE IF NOT EXISTS project_contributions(
            idea INTEGER NOT NULL, account TEXT NOT NULL, ideas INTEGER NOT NULL,
            notes INTEGER NOT NULL, joined INTEGER NOT NULL,
            PRIMARY KEY(idea,account)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS contributions_by_account ON project_contributions(account);
        CREATE VIEW IF NOT EXISTS admin_project_totals AS
            SELECT account,sum(ideas) AS ideas,sum(notes) AS notes,sum(joined) AS joined
            FROM project_contributions GROUP BY account;
        CREATE VIEW IF NOT EXISTS admin_reviews AS
            SELECT c.id FROM project_cards c JOIN reviewed r
            ON r.idea=c.id AND r.version=c.updated;
        """)
        users.init(db)
        banners.init(db)
        observability.init(db)
        rebuild_projections(db)


def refresh_project_projections(db, key: int):
    """Replace one project's read models from the final state of the write transaction."""
    db.execute('DELETE FROM project_contributions WHERE idea=?', (key,))
    db.execute('DELETE FROM project_cards WHERE id=?', (key,))
    row = db.execute("""
        SELECT i.id,i.author,i.body,i.benefit,i.created,a.updated,v.version
        FROM ideas i JOIN activity a ON a.idea=i.id JOIN project_versions v ON v.idea=i.id
        WHERE i.id=?""", (key,)).fetchone()
    if row is None:
        if db.execute('SELECT 1 FROM ideas WHERE id=?', (key,)).fetchone():
            raise RuntimeError('missing activity or project revision')
        return
    members = [r[0] for r in db.execute(
        'SELECT person FROM people WHERE idea=? ORDER BY rowid', (key,))]
    notes = db.execute(
        'SELECT author,body,created FROM notes WHERE idea=? ORDER BY rowid', (key,)).fetchall()
    db.execute('INSERT INTO project_cards VALUES(?,?,?,?,?,?,?,?,?)',
               (*row, json.dumps(members), json.dumps(notes)))
    counts = {row[1]: [1, 0, 0]}
    for author, _, _ in notes:
        counts.setdefault(author, [0, 0, 0])[1] += 1
    for member in members:
        counts.setdefault(member, [0, 0, 0])[2] += 1
    db.executemany('INSERT INTO project_contributions VALUES(?,?,?,?,?)',
                   [(key, actor, *values) for actor, values in counts.items()])


def rebuild_projections(db):
    """Atomic replacement. No history, visit or delivery side effects."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM project_contributions')
        db.execute('DELETE FROM project_cards')
        for key, in db.execute('SELECT id FROM ideas'):
            refresh_project_projections(db, key)
        if db.execute('SELECT count(*) FROM ideas').fetchone()[0] != db.execute(
                'SELECT count(*) FROM project_cards').fetchone()[0]:
            raise RuntimeError('incomplete project projection')


def name_map():
    try:
        names={n['id']:n['n'].strip() for n in json.loads(settings.GRAPH.read_bytes())['nodes'] if n.get('n')}
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return None
    return names


def record_guest(digest, now):
    with closing(sqlite3.connect(settings.DB, timeout=0.25)) as db, db:
        db.execute('DELETE FROM guest_visits WHERE last<=?', (now-86400,))
        db.execute("""INSERT INTO guest_visits VALUES(?,?) ON CONFLICT(digest)
                      DO UPDATE SET last=max(last,excluded.last)""", (digest, now))


def guests_last_day(db, now):
    return db.execute('SELECT count(*) FROM guest_visits WHERE last>?', (now-86400,)).fetchone()[0]


def display_names():
    names = name_map() or {}
    def name(a):
        return names.get(a) or a[:5]+'…'+a[-4:]
    return name

def project_path(db) -> ProjectPath:
    added = {'links': {}, 'tasks': {}}
    for table, query in (('links', 'SELECT target,source,added_by FROM links ORDER BY at,source'),
                         ('tasks', 'SELECT idea,task,added_by FROM tasks ORDER BY at,task')):
        for key, value, account in db.execute(query):
            added[table].setdefault(key, {})[value] = account
    return ProjectPath({
        key: Card(phase, tuple(json.loads(members)), added['links'].get(key, {}),
                  added['tasks'].get(key, {}))
        for key, phase, members in db.execute(
            'SELECT c.id,p.phase,c.members_json FROM project_cards c JOIN phases p ON p.idea=c.id')})


def listing(db, user):
    name = display_names()
    path = project_path(db)
    owners = dict(db.execute('SELECT id,author FROM project_cards'))
    admin = user == settings.ADMIN
    cards = []
    for key, author, body, benefit, created, updated, version, members_json, notes_json in db.execute(
            'SELECT * FROM project_cards ORDER BY updated DESC,id DESC'):
        members = json.loads(members_json)
        notes = [dict(author=name(a), body=b, created=t) for a, b, t in json.loads(notes_json)]
        card, chain = path.cards[key], path.chain(key)
        cards.append(dict(id=key, author=name(author), body=body, benefit=benefit, created=created,
                          updated=updated, version=version, notes=notes,
                          canDelete=can_delete(author, user, bool(notes), members,
                                               bool(path.later(key) or card.tasks)),
                          people=list(map(name, members)), joined=user in members,
                          phase=card.phase, canMove=may_change(user, admin, author),
                          sources=[dict(id=k, canRemove=may_change(user, admin, a, author, owners[k]))
                                   for k, a in card.sources.items()],
                          tasks=[dict(id=k, canRemove=may_change(user, admin, a, author))
                                 for k, a in card.tasks.items()],
                          chain=sorted(chain), waiting=path.waiting(key)))
    return dict(telegramKnown=telegram_known(user), notifyAllowed=consent.active(db, user),
                admin=admin, me=name(user) if user else None, ideas=cards)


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
    reviewed={row[0] for row in db.execute('SELECT id FROM admin_reviews')}
    for item in result['ideas']:
        item['reviewed']=item['id'] in reviewed
    name=display_names()
    users={}
    def profile(account):
        if account not in users:
            users[account]=dict(name=name(account),address=account[:5]+'…'+account[-4:],
                                first=None,last=None,ideas=0,notes=0,joined=0,actions=[])
        return users[account]
    for account,first,last in db.execute('SELECT * FROM visits'):
        profile(account).update(first=first,last=last)
    for account,ideas,notes,joined in db.execute('SELECT * FROM admin_project_totals'):
        profile(account).update(ideas=ideas,notes=notes,joined=joined)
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


class SQLiteProjectRepository:
    """One instance per transaction. Keep a snapshot of persisted collections."""

    def __init__(self, db: sqlite3.Connection, stage):
        self.db = db
        self.stage = stage
        self._loaded = {}
        self._snapshots = {}

    def get(self, key: ProjectId) -> Project | None:
        if key in self._loaded:
            project = self._loaded[key]
            return None if project.deleted else project
        args = (key.value,)
        row = self.db.execute("""SELECT i.author,i.body,i.benefit,i.created,v.version,p.phase
            FROM ideas i JOIN project_versions v ON v.idea=i.id JOIN phases p ON p.idea=i.id
            WHERE i.id=?""", args).fetchone()
        if row is None:
            return None
        members = self.db.execute('SELECT person FROM people WHERE idea=? ORDER BY rowid', args)
        notes = self.db.execute('SELECT author,body,created FROM notes WHERE idea=? ORDER BY rowid', args)
        project = Project(key, User(StellarAddress(row[0])), ProjectDescription(row[1], row[2]), row[3],
                          (Participation(User(StellarAddress(a))) for a, in members),
                          ((Proposal(User(StellarAddress(a)), body), at) for a, body, at in notes),
                          version=row[4], phase=Phase(row[5]), sources=self._sources(key),
                          derived=self._derived(key), tasks=self._tasks(key))
        self._remember(project)
        return project

    def _sources(self, key: ProjectId):
        return [(ProjectId(k), Link(Phase(phase), User(StellarAddress(a))))
                for k, phase, a in self.db.execute("""
                    SELECT l.source,p.phase,l.added_by FROM links l JOIN phases p ON p.idea=l.source
                    WHERE l.target=? ORDER BY l.at,l.source""", (key.value,))]

    def _derived(self, key: ProjectId):
        return [(ProjectId(k), Phase(phase)) for k, phase in self.db.execute("""
            SELECT l.target,p.phase FROM links l JOIN phases p ON p.idea=l.target
            WHERE l.source=?""", (key.value,))]

    def _tasks(self, key: ProjectId):
        return [(TaskId(k), User(StellarAddress(a))) for k, a in self.db.execute(
            'SELECT task,added_by FROM tasks WHERE idea=? ORDER BY at,task', (key.value,))]

    def find(self, author: str, body: str) -> Project | None:
        row = self.db.execute('SELECT id FROM ideas WHERE author=? AND body=?', (author, body)).fetchone()
        return self.get(ProjectId(row[0])) if row else None

    def _remember(self, project: Project, revision: int | None = None):
        self._loaded[project.id] = project
        self._snapshots[project.id] = (project.participants, len(project.proposals),
                                       len(project.pending_events),
                                       project.version if revision is None else revision)

    def next_id(self) -> ProjectId:
        # BEGIN IMMEDIATE serializes allocation. Never reuse IDs seen by stale tabs.
        return ProjectId(self.db.execute("""
            SELECT max(coalesce((SELECT max(id) FROM ideas),0),
                       coalesce((SELECT max(id) FROM retired),0))+1""").fetchone()[0])

    def recent(self, actor: str, kind: str, since: float) -> int:
        if kind == 'change':
            return self.db.execute("""SELECT count(*) FROM events WHERE account=? AND at>?
                AND action IN ('phase','link','unlink','attach','detach')""", (actor, since)).fetchone()[0]
        table = {'create': 'ideas', 'note': 'notes'}[kind]
        return self.db.execute(f'SELECT count(*) FROM {table} WHERE author=? AND created>?',
                               (actor, since)).fetchone()[0]

    def save(self, project: Project) -> None:
        if not self.db.in_transaction:
            raise RuntimeError('save requires an active unit of work')
        key = project.id.value
        if project.id in self._loaded and self._loaded[project.id] is not project:
            raise Conflict
        members, note_count, offset, expected = self._snapshots.get(project.id, ((), 0, 0, 0))
        changes = project.pending_events[offset:]
        if not changes:
            return
        if project.id not in self._loaded:
            if not isinstance(changes[0], ProjectCreated) or key != self.next_id().value:
                raise Conflict
            result = self.db.execute("""
                INSERT INTO ideas VALUES(?,?,?,?,?)
                ON CONFLICT(author,body) DO NOTHING""",
                (key, project.author.address.value, project.description.body,
                 project.description.benefit, int(project.created_at)))
            if not result.rowcount:
                return
            self.db.execute('INSERT INTO project_versions VALUES(?,1)', (key,))
        else:
            result = self.db.execute("""
                UPDATE project_versions SET version=version+1 WHERE idea=? AND version=?""",
                (key, expected))
            if result.rowcount != 1:
                raise Conflict
        if project.deleted:
            self.db.execute('INSERT INTO retired VALUES(?)', (key,))
            for table in ('people', 'project_versions', 'activity', 'phases', 'tasks'):
                self.db.execute(f'DELETE FROM {table} WHERE idea=?', (key,))
            self.db.execute('DELETE FROM links WHERE target=?', (key,))
            self.db.execute('DELETE FROM ideas WHERE id=?', (key,))
        else:
            current = project.participants
            # Keep the longest prefix already in row order, including leave/rejoin batches.
            previous = iter(members)
            retained = set()
            for member in current:
                if member not in previous:
                    break
                retained.add(member)
            self.db.executemany('DELETE FROM people WHERE idea=? AND person=?',
                                [(key, m.user.address.value) for m in set(members) - retained])
            self.db.executemany('INSERT INTO people VALUES(?,?)',
                                [(key, m.user.address.value) for m in current if m not in retained])
            self.db.executemany('INSERT INTO notes VALUES(?,?,?,?)',
                                [(key, n.author.address.value, n.body, int(at))
                                 for n, at in project.proposals[note_count:]])
            self.db.execute('INSERT OR REPLACE INTO phases VALUES(?,?)', (key, project.phase.value))
            for event in changes:
                self._save_connection(key, event)
            self.db.execute('INSERT OR REPLACE INTO activity(idea,updated) VALUES(?,?)',
                            (key, changes[-1].at))
        self.stage(project, changes, expected + 1)
        self._remember(project, expected + 1)

    def _save_connection(self, key: int, event: ProjectEvent) -> None:
        match event:
            case SourceLinked():
                self.db.execute('INSERT INTO links VALUES(?,?,?,?)',
                                (key, event.source, event.actor.value, event.at))
            case SourceUnlinked():
                self.db.execute('DELETE FROM links WHERE target=? AND source=?', (key, event.source))
            case TaskAttached():
                self.db.execute('INSERT INTO tasks VALUES(?,?,?,?)',
                                (key, event.task, event.actor.value, event.at))
            case TaskDetached():
                self.db.execute('DELETE FROM tasks WHERE idea=? AND task=?', (key, event.task))


class SQLiteUnitOfWork:
    def __init__(self, db: sqlite3.Connection, bus: EventBus):
        self.db = db
        self.bus = bus
        self._active = False

    def __enter__(self):
        self.db.execute('BEGIN IMMEDIATE')
        self._active = True
        self._batches = []
        self.projects = SQLiteProjectRepository(self.db, self._stage)
        return self

    def identify(self, actor, now):
        return identify(users.SQLiteDirectory(self.db), actor, now)

    def visit(self, actor: str, at: float) -> None:
        banners.arrive(self.db, actor, at)
        self.db.execute("""INSERT INTO visits VALUES(?,?,?) ON CONFLICT(account)
                           DO UPDATE SET last=excluded.last""", (actor, at, at))

    def _stage(self, project, changes, revision):
        self._batches.append((project, changes, revision))

    def __exit__(self, exc_type, exc, tb):
        if self._active:
            self.db.rollback()
            self._active = False
        self._batches.clear()

    def commit(self):
        if not self._active:
            raise RuntimeError('no active transaction')
        for _, changes, revision in self._batches:
            for event in changes:
                self._record(event, revision)
        for key in dict.fromkeys(project.id.value for project, _, _ in self._batches):
            SQLiteReviews(self.db).invalidate(key)
            refresh_project_projections(self.db, key)
        self.db.commit()
        self._active = False
        for project, changes, _ in self._batches:
            project.acknowledge(len(changes))

    def _record(self, event: ProjectEvent, revision: int):
        self.db.execute('INSERT INTO events VALUES(?,?,?,?)',
                        (event.actor.value, event.kind, event.project_id.value, event.at))
        insert = 'INSERT INTO outbox(subscriber,delivery_id,kind,payload) VALUES(?,?,?,?)'
        def enqueue(name, kind, body, message):
            token = uuid.uuid4().hex
            self.db.execute(insert, (name, token, kind, body))
            observability.queued(self.db, name, token, kind, message)

        payload = encode_event(event)
        for name in self.bus.recipients(event):
            enqueue(name, event.kind, payload, event)
        for name, topic, body in self.bus.integration.deliveries(event, revision):
            enqueue(name, topic, body, IntegrationEvent.from_json(body))


class SQLiteReviews:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def revision(self, key: int) -> tuple[int, float] | None:
        return self.db.execute("""
            SELECT v.version,a.updated FROM project_versions v
            JOIN activity a ON a.idea=v.idea WHERE v.idea=?""", (key,)).fetchone()

    def invalidate(self, key: int) -> None:
        # Even two edits with the same timestamp invalidate the previous review.
        self.db.execute('DELETE FROM reviewed WHERE idea=?', (key,))

    def mark(self, key: int, updated: float, reviewed: bool) -> None:
        if reviewed:
            self.db.execute('INSERT OR REPLACE INTO reviewed VALUES(?,?)', (key, updated))
        else:
            self.db.execute('DELETE FROM reviewed WHERE idea=?', (key,))


class SQLiteQueries:
    """Read each response from one consistent, read-only snapshot."""

    def _read(self, query, *args):
        from pathlib import Path
        uri = Path(settings.DB).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            return query(db, *args)

    def check_access(self, actor: str) -> None:
        user = self._read(lambda db: users.SQLiteDirectory(db).get(StellarAddress(actor)))
        if user:
            user.require_active()

    def banners(self, actor):
        names = name_map()
        missing = names is not None and names.get(actor) in (None, '', actor, actor[:5]+'…'+actor[-4:])
        return self._read(lambda db: banners.read(db, actor, settings.ADMIN, missing,
                                                   consent.active(db, actor)))

    def monitor(self, correlation_id=None) -> dict:
        return self._read(observability.snapshot, correlation_id)

    def listing(self, actor: str) -> dict:
        return self._read(listing, actor)

    def path(self) -> ProjectPath:
        return self._read(project_path)

    def dashboard(self) -> dict:
        return self._read(dashboard)

    def status(self, actor: str) -> dict:
        return self._read(lambda db: dict(allowed=consent.active(db, actor),
                                          telegramKnown=telegram_known(actor)))


class SQLiteNotifications:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def _address(self, user_id: uuid.UUID) -> str:
        address = users.SQLiteDirectory(self.db).resolve(user_id)
        if address is None:
            raise Forbidden
        return address.value

    def issue(self, user_id: uuid.UUID) -> dict:
        return consent.issue(self.db, self._address(user_id))

    def revoke(self, user_id: uuid.UUID) -> None:
        consent.revoke(self.db, self._address(user_id))


_EVENT_TYPES = {cls.kind: cls for cls in (
    ProjectCreated, ParticipantJoined, ParticipantLeft, ProposalAdded, PhaseChanged, SourceLinked,
    SourceUnlinked, TaskAttached, TaskDetached, ProjectDeleted)}
_log = logging.getLogger('uvicorn.error')


class UnsupportedEventVersion(ValueError):
    pass


def encode_event(event: ProjectEvent) -> str:
    fields = asdict(event)
    fields['schema_version'] = event.schema_version
    for key in ('event_id', 'correlation_id', 'causation_id'):
        if fields[key] is not None:
            fields[key] = str(fields[key])
    return json.dumps(fields)


def _upgrade_legacy(kind, payload, fields):
    # Reuse the original bytes for the pre-UUID fallback used by Inbox.
    if 'event_id' not in fields:
        fields['event_id'] = str(uuid.uuid5(uuid.NAMESPACE_URL, f'montelibero-projects:{kind}:{payload}'))
    fields['correlation_id'] = fields['event_id']
    fields['causation_id'] = None
    return 1


def decode_event(kind, payload):
    fields = json.loads(payload)
    event_type = _EVENT_TYPES[kind]
    if 'schema_version' not in fields:
        version = _upgrade_legacy(kind, payload, fields)
    else:
        version = fields.pop('schema_version')
    if type(version) is not int or version != event_type.schema_version:
        raise UnsupportedEventVersion(kind, version)
    fields['event_id'] = uuid.UUID(fields['event_id'])
    fields['correlation_id'] = uuid.UUID(fields['correlation_id'])
    if fields['causation_id'] is not None:
        fields['causation_id'] = uuid.UUID(fields['causation_id'])
    fields['project_id'] = ProjectId(**fields['project_id'])
    fields['actor'] = StellarAddress(**fields['actor'])
    if kind == ProjectCreated.kind:
        fields['description'] = ProjectDescription(**fields['description'])
    return event_type(**fields)


MAX_ATTEMPTS = 5


def _failed(db, name, delivery_id, attempts, error) -> bool:
    error_type = type(error).__name__
    if attempts >= MAX_ATTEMPTS:
        with db:
            db.execute("""
                INSERT INTO dead_letters(delivery_id,subscriber,kind,payload,attempts,failed_at,error_type)
                SELECT delivery_id,subscriber,kind,payload,?, ?, ? FROM outbox WHERE delivery_id=?""",
                (attempts, time.time(), error_type, delivery_id))
            db.execute('DELETE FROM outbox WHERE delivery_id=?', (delivery_id,))
            observability.transition(db, delivery_id, 'dead', attempts, error_type)
        _log.error('Dead letter %s for %s after %d attempts (%s)',
                   delivery_id, name, attempts, error_type)
        return True
    delay = 2 ** (attempts - 1)
    with db:
        db.execute('UPDATE outbox SET attempts=?,retry_at=? WHERE delivery_id=?',
                   (attempts, time.time() + delay, delivery_id))
        observability.transition(db, delivery_id, 'retry', attempts, error_type)
    _log.warning('Delivery %s to %s failed (%s), retry in %ds',
                 delivery_id, name, error_type, delay)
    return False


def deliver_one(db, name: str, handler: EventHandler | IntegrationHandler) -> bool:
    """One worker per subscriber. True means the queue advanced."""
    row = db.execute(
        'SELECT delivery_id,kind,payload,attempts,retry_at FROM outbox '
        'WHERE subscriber=? ORDER BY seq LIMIT 1', (name,)).fetchone()
    if not row or row[4] > time.time():
        return False
    delivery_id, kind, payload, attempts, _ = row
    try:
        if name.startswith(PREFIX):
            event = IntegrationEvent.from_json(payload)
            if event.topic.value != kind:
                raise ValueError('topic does not match payload')
        else:
            event = decode_event(kind, payload)
    except Exception as error:
        return _failed(db, name, delivery_id, attempts + 1, error)
    key = (name, str(event.event_id))
    seen = db.execute('SELECT 1 FROM inbox WHERE subscriber=? AND event_id=?', key).fetchone()
    started = time.monotonic()
    if not seen:
        try:
            with message_scope(event.correlation_id, event.event_id):
                handler(delivery_id, event)
        except Exception as error:
            return _failed(db, name, delivery_id, attempts + 1, error)
    elapsed = round((time.monotonic() - started) * 1000, 3)
    # A storage fault must roll back both writes, not count as a handler failure.
    with db:
        if not seen:
            db.execute('INSERT INTO inbox(subscriber,event_id,processed_at) VALUES(?,?,?)',
                       (*key, time.time()))
        db.execute('DELETE FROM outbox WHERE delivery_id=?', (delivery_id,))
        observability.transition(db, delivery_id, 'duplicate' if seen else 'delivered',
                                 attempts + 1, elapsed_ms=elapsed)
    return True


def requeue(db, delivery_id: str) -> bool:
    """Move one failed delivery to the tail, preserving its payload and identity."""
    with db:
        result = db.execute("""
            INSERT INTO outbox(subscriber,delivery_id,kind,payload)
            SELECT subscriber,delivery_id,kind,payload FROM dead_letters WHERE delivery_id=?""",
            (delivery_id,))
        if not result.rowcount:
            return False
        db.execute('DELETE FROM dead_letters WHERE delivery_id=?', (delivery_id,))
        observability.transition(db, delivery_id, 'requeued', 0)
    return True


def launch_worker(name: str, handler: EventHandler | IntegrationHandler):
    def run():
        while True:
            try:
                with closing(sqlite3.connect(settings.DB)) as db:
                    while True:
                        advanced = deliver_one(db, name, handler)
                        observability.heartbeat(name)
                        if not advanced:
                            time.sleep(1)
            except sqlite3.Error as error:
                _log.error('Outbox %s unavailable (%s)', name, type(error).__name__)
                time.sleep(5)

    threading.Thread(target=run, name='outbox-' + name, daemon=True).start()


def _main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description='Maintain project projections and failed deliveries')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('rebuild-projections')
    actions.add_parser('dead-letters')
    actions.add_parser('requeue').add_argument('delivery_id')
    args = parser.parse_args()
    mode = 'ro' if args.action == 'dead-letters' else 'rw'
    uri = Path(settings.DB).resolve().as_uri() + '?mode=' + mode
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if args.action == 'rebuild-projections':
            rebuild_projections(db)
            print('Rebuilt', db.execute('SELECT count(*) FROM project_cards').fetchone()[0], 'cards')
        elif args.action == 'dead-letters':
            db.row_factory = sqlite3.Row
            for row in db.execute('SELECT delivery_id,subscriber,kind,attempts,failed_at,error_type '
                                  'FROM dead_letters ORDER BY failed_at,delivery_id'):
                print(json.dumps(dict(row)))
        elif not requeue(db, args.delivery_id):
            parser.error('unknown or already requeued delivery')
        else:
            print('Requeued', args.delivery_id)


if __name__ == '__main__':
    _main()
