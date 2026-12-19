"""Durable UUIDs and the bridge from existing Stellar-address records."""
from uuid import UUID, uuid4
import time

from ...application.users import LocalUser, Status
from ...domain.value_objects import StellarAddress


class SQLiteDirectory:
    def __init__(self, db):
        self.db = db

    def get(self, address):
        row = self.db.execute("""
            SELECT u.user_id,u.status,u.registered_at,v.last
            FROM local_users u LEFT JOIN visits v ON v.account=u.account
            WHERE u.account=?""", (address.value,)).fetchone()
        if row:
            return LocalUser(UUID(row[0]), address, Status(row[1]), row[2], row[3])

    def register(self, address, now):
        self.db.execute("""INSERT INTO local_users(user_id,account,registered_at)
            VALUES(?,?,?) ON CONFLICT(account) DO NOTHING""",
            (str(uuid4()), address.value, now))
        return self.get(address)

    def resolve(self, user_id):
        row = self.db.execute("SELECT account FROM local_users WHERE user_id=? AND status='active'",
                              (str(user_id),)).fetchone()
        return StellarAddress(row[0]) if row else None


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS local_users(
            user_id TEXT PRIMARY KEY NOT NULL, account TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','blocked')),
            registered_at REAL NOT NULL);
        CREATE VIEW IF NOT EXISTS subscriptions AS
            SELECT u.user_id,'telegram' AS channel,p.at AS subscribed_at
            FROM notify_permissions p JOIN local_users u ON u.account=p.account;
    """)
    with db:
        db.execute('BEGIN IMMEDIATE')
        known = db.execute("""
            SELECT account,min(at) FROM (
                SELECT account,first AS at FROM visits UNION ALL
                SELECT account,at FROM events UNION ALL
                SELECT author,created FROM ideas UNION ALL
                SELECT author,created FROM notes UNION ALL
                SELECT person,NULL FROM people UNION ALL
                SELECT account,at FROM notify_permissions UNION ALL
                SELECT account,NULL FROM notify_links
            ) WHERE account NOT IN (SELECT account FROM local_users)
            GROUP BY account""").fetchall()
        now = time.time()
        db.executemany('INSERT INTO local_users(user_id,account,registered_at) VALUES(?,?,?)',
                       [(str(uuid4()), account, at if at is not None else now) for account, at in known])
