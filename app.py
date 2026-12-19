"""Общее дело Монтелиберо. Caddy verifies SEP-10 before passing identity."""
import consent
import json, os, re, socketserver, sqlite3, time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from contextlib import closing

BASE = Path(__file__).parent
DATA = Path(os.environ.get('PROJECTS_DATA', BASE / 'data'))
DB = str(DATA / 'list.db')
SOCK = os.environ.get('PROJECTS_SOCKET', str(DATA / 'http.sock'))
GRAPH = Path(os.environ.get('PROJECTS_GRAPH', DATA / 'graph.json'))
ORIGIN = os.environ.get('PROJECTS_ORIGIN', 'http://127.0.0.1:18763')
ADMIN = os.environ.get('PROJECTS_ADMIN') or None
ASSETS = {'': ('index.html','text/html'), 'app.js': ('app.js','text/javascript'),
          'style.css': ('style.css','text/css')}

def init():
    with closing(sqlite3.connect(DB)) as db:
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

def field(data,key,limit):
    value = data.get(key,'')
    if not isinstance(value,str) or len(value)>limit or '\0' in value:
        raise ValueError
    value.encode()
    return value.strip()

def change(db,user,data):
    if not isinstance(data,dict):
        raise ValueError
    db.execute('BEGIN IMMEDIATE')
    if data.get('action')=='create':
        body = field(data,'body',2000)
        if not body:
            raise ValueError
        benefit = field(data,'benefit',1000)
        if db.execute('SELECT count(*) FROM ideas WHERE author=? AND created>?',
                      (user,time.time()-60)).fetchone()[0]>=5:
            return 429
        # Never reuse a deleted card's id, even with an older browser tab open.
        changed=db.execute('''INSERT OR IGNORE INTO ideas(id,author,body,benefit,created)
                    SELECT max(coalesce((SELECT max(id) FROM ideas),0),
                               coalesce((SELECT max(id) FROM retired),0))+1,?,?,?,?''',
                   (user,body,benefit,int(time.time())))
        i=changed.lastrowid
    else:
        i = data.get('id')
        if type(i)!=int or not 0<i<2**63:
            raise ValueError
        row=db.execute('SELECT author FROM ideas WHERE id=?',(i,)).fetchone()
        if not row:
            return 409
        action=data.get('action')
        if action=='participate' and type(data.get('join')) is bool:
            changed=db.execute('INSERT OR IGNORE INTO people VALUES(?,?)' if data['join'] else
                       'DELETE FROM people WHERE idea=? AND person=?',(i,user))
        elif action=='note':
            body=field(data,'body',1000)
            if not body:
                raise ValueError
            if db.execute('SELECT count(*) FROM notes WHERE author=? AND created>?',
                          (user,time.time()-60)).fetchone()[0]>=5:
                return 429
            changed=db.execute('INSERT OR IGNORE INTO notes VALUES(?,?,?,?)',(i,user,body,int(time.time())))
        elif action=='delete':
            if row[0]!=user:
                return 403
            if (db.execute('SELECT 1 FROM notes WHERE idea=?',(i,)).fetchone() or
                db.execute('SELECT 1 FROM people WHERE idea=? AND person<>?',(i,user)).fetchone()):
                return 409
            db.execute('INSERT INTO retired VALUES(?)',(i,))
            db.execute('DELETE FROM people WHERE idea=?',(i,))
            db.execute('DELETE FROM reviewed WHERE idea=?',(i,))
            db.execute('DELETE FROM activity WHERE idea=?',(i,))
            changed=None
            db.execute('DELETE FROM ideas WHERE id=?',(i,))
        else:
            raise ValueError
    if changed is not None and changed.rowcount:
        db.execute('INSERT OR REPLACE INTO activity(idea,updated) VALUES(?,?)',(i,time.time()))
    if changed is None or changed.rowcount:
        action=data['action']
        if action=='participate':
            action='join' if data['join'] else 'leave'
        db.execute('INSERT INTO events VALUES(?,?,?,?)',(user,action,i,time.time()))
    db.commit()
    return 200

def visit(db,user):
    now=time.time()
    db.execute('''INSERT INTO visits VALUES(?,?,?) ON CONFLICT(account)
                  DO UPDATE SET last=excluded.last''',(user,now,now))
    db.commit()

def display_names():
    try:
        names={n['id']:n['n'].strip() for n in json.loads(GRAPH.read_bytes())['nodes'] if n.get('n')}
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        names={}
    def name(a):
        return names.get(a) or a[:5]+'…'+a[-4:]
    return name

def listing(db,user):
    name=display_names()
    db.execute('BEGIN')
    people={}
    for i,a in db.execute('SELECT idea,person FROM people ORDER BY rowid'):
        people.setdefault(i,[]).append(a)
    notes={}
    for i,a,b,t in db.execute('SELECT idea,author,body,created FROM notes ORDER BY rowid'):
        notes.setdefault(i,[]).append(dict(author=name(a),body=b,created=t))
    return dict(telegramKnown=telegram_known(user),notifyAllowed=consent.active(db,user),admin=user==ADMIN,me=name(user) if user else None,ideas=[
        dict(id=i,author=name(a),body=b,benefit=h,created=t,updated=updated,
             notes=notes.get(i,[]),canDelete=user==a and i not in notes and
             all(person==user for person in people.get(i,[])),
             people=list(map(name,people.get(i,[]))),joined=user in people.get(i,[]))
        for i,a,b,h,t,updated in db.execute('''SELECT i.*,a.updated FROM ideas i
            JOIN activity a ON a.idea=i.id ORDER BY a.updated DESC,i.id DESC''')])

def review(db,data):
    if not isinstance(data,dict) or type(data.get('reviewed')) is not bool:
        return 400
    i=data.get('id')
    if type(i)!=int or not 0<i<2**63:
        return 400
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT updated FROM activity WHERE idea=?',(i,)).fetchone()
    if not row or data.get('updated')!=row[0]:
        return 409
    if data['reviewed']:
        db.execute('INSERT OR REPLACE INTO reviewed VALUES(?,?)',(i,row[0]))
    else:
        db.execute('DELETE FROM reviewed WHERE idea=?',(i,))
    db.commit()
    return 200

CONTACT_DIR=Path(os.environ.get('PROJECTS_CONTACTS', DATA / 'contacts'))
def snapshot(filename,lifetime):
    p=CONTACT_DIR/filename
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
    result=listing(db,ADMIN)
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
        u['self']=a==ADMIN
        rec=contacts.get(a,{}) if a==ADMIN else {}
        u['notifyAllowed']=a in allowed
        u['telegram']=allowed.get(a) or rec.get('nick') or public.get(a)
        u['dialog']=True if a in allowed else rec.get('dialog')
    result['users']=sorted(users.values(),key=lambda u:max(u['last'] or 0,
        u['actions'][0]['at'] if u['actions'] else 0),reverse=True)
    return result

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,data,mime='application/json'):
        if not isinstance(data,bytes):
            data=json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_app(self):
        path=self.path.split('?')[0].removeprefix('/dela/')
        if self.command=='GET' and path in ASSETS:
            f,m=ASSETS[path]
            return self.reply(200,(BASE/f).read_bytes(),m)
        private=path=='admin' or path.startswith('admin/')
        if private:
            if not ADMIN or self.headers.get_all('X-Auth-Account')!=[ADMIN]:
                return self.reply(403,'Доступ к панели закрыт.'.encode(),'text/plain')
            if path!='admin/data':
                pages={'admin':('admin.html','text/html'),'admin/':('admin.html','text/html'),
                       'admin/ui.js':('admin.js','text/javascript'),'admin/ui.css':('admin.css','text/css')}
                if self.command!='GET' or path not in pages:
                    return self.reply(404,{})
                f,m=pages[path]
                return self.reply(200,(BASE/f).read_bytes(),m)
        if not private and path not in ('list','account'):
            return self.reply(404,{})
        user=self.headers.get('X-Auth-Account','') if private or path=='account' else ''
        if path=='account' and not re.fullmatch('G[A-Z2-7]{55}',user):
            return self.reply(401,{})
        with closing(sqlite3.connect(DB)) as db:
            if self.command=='POST':
                if not user or self.headers.get('Origin')!=ORIGIN or self.headers.get_content_type()!='application/json':
                    return self.reply(403,{})
                try:
                    size=int(self.headers.get('Content-Length',0))
                    if not 0<size<=24000:
                        raise ValueError
                    data=json.loads(self.rfile.read(size))
                    if not private and isinstance(data,dict) and data.get('action')=='notify':
                        if data.get('op')=='link':
                            return self.reply(200,consent.issue(db,user))
                        if data.get('op')=='revoke':
                            consent.revoke(db,user)
                        elif data.get('op')!='status':
                            return self.reply(400,{})
                        return self.reply(200,dict(allowed=consent.active(db,user),telegramKnown=telegram_known(user)))
                    status=review(db,data) if private else change(db,user,data)
                except (ValueError,RecursionError):
                    return self.reply(400,{})
                if status!=200:
                    return self.reply(status,{})
            if user:
                visit(db,user)
            self.reply(200,dashboard(db) if private else listing(db,user))
    do_GET=do_POST=handle_app

if __name__=='__main__':
    DATA.mkdir(mode=0o700,parents=True,exist_ok=True)
    init()
    if os.environ.get('PROJECTS_BOT_USER'):
        consent.start(DB)
    Path(SOCK).unlink(missing_ok=True)
    with socketserver.UnixStreamServer(SOCK,Handler) as server:
        os.chmod(SOCK,0o660)
        server.serve_forever()
