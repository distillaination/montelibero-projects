"""One-time links between the Projects site and MonteNetBot."""
import os, hashlib, json, pwd, re, secrets, socket, socketserver, sqlite3, struct, threading, time
from contextlib import closing
from ...application.users import identify
from ..persistence.users import SQLiteDirectory

SOCKET='\0' + os.environ.get('PROJECTS_BOT_SOCKET', 'projects-consent-demo-v1')
def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS notify_links(account TEXT PRIMARY KEY,digest TEXT UNIQUE,expires INTEGER);
        CREATE TABLE IF NOT EXISTS notify_permissions(account TEXT PRIMARY KEY,nick TEXT,at INTEGER);
    """)

def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()

def active(db,user):
    return bool(user and db.execute("""
        SELECT 1 FROM subscriptions s JOIN local_users u ON s.user_id=u.user_id
        WHERE u.account=? AND u.status='active' AND s.channel='telegram'""", (user,)).fetchone())

def issue(db,user):
    now=int(time.time())
    key=secrets.token_urlsafe(24)
    db.execute('BEGIN IMMEDIATE')
    identify(SQLiteDirectory(db), user, now)
    db.execute('DELETE FROM notify_links WHERE expires<=?',(now,))
    if active(db,user):
        db.rollback()
        return dict(allowed=True)
    db.execute('INSERT OR REPLACE INTO notify_links VALUES(?,?,?)',(user,'start:'+digest(key),now+600))
    db.commit()
    return dict(allowed=False,token=key)

def revoke(db,user):
    db.execute('BEGIN IMMEDIATE')
    for table in ('notify_links','notify_permissions'):
        db.execute('DELETE FROM '+table+' WHERE account=?',(user,))
    db.commit()

def respond(db,msg):
    token=msg.get('token')
    op=msg.get('op')
    accounts=msg.get('accounts')
    if not isinstance(token,str) or not re.fullmatch('[a-zA-Z0-9_-]{32}',token) or not isinstance(accounts,list) or op not in ('check','yes','no'):
        return dict(status='invalid')
    db.execute('BEGIN IMMEDIATE')
    hashed = digest(token)
    row=db.execute('''SELECT l.account,l.digest FROM notify_links l
        JOIN local_users u ON l.account=u.account AND u.status='active'
        WHERE l.digest IN (?,?) AND l.expires>?''',
        (hashed, 'start:'+hashed, time.time())).fetchone()
    if not row:
        db.rollback()
        return dict(status='expired')
    a=row[0]
    if a not in accounts:
        db.rollback()
        return dict(status='different')
    # Only new links explicitly offered as subscriptions accept the bot's /start.
    if row[1].startswith('start:'):
        if op != 'check':
            db.rollback()
            return dict(status='invalid')
        op = 'yes'
        msg = {}
    if op=='check':
        db.rollback()
        return dict(status='ready',short=a[:5]+'…'+a[-4:])
    db.execute('DELETE FROM notify_links WHERE account=?',(a,))
    if op=='yes':
        nick=msg.get('nick')
        if not isinstance(nick,str) or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{3,31}',nick):
            nick=None
        db.execute('INSERT OR REPLACE INTO notify_permissions VALUES(?,?,?)',(a,nick,int(time.time())))
    db.commit()
    return dict(status=op)

class Callback(socketserver.StreamRequestHandler):
    def handle(self):
        _,uid,_=struct.unpack('3i',self.request.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        if uid!=pwd.getpwnam(os.environ['PROJECTS_BOT_USER']).pw_uid:return
        self.request.settimeout(3)
        try:
            msg=json.loads(self.rfile.readline(16384))
            if not isinstance(msg,dict):return
            with closing(sqlite3.connect(self.server.db_path)) as db:
                reply=respond(db,msg)
            self.wfile.write(json.dumps(reply).encode()+b'\n')
        except (ValueError,OSError,RecursionError):
            return

def start(path):
    listener=socketserver.UnixStreamServer(SOCKET,Callback)
    listener.db_path=path
    threading.Thread(target=listener.serve_forever,daemon=True).start()
