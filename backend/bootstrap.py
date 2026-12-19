"""Composition root. One SQLite connection per request."""
from contextlib import closing
import sqlite3
import time

from . import settings
from .application import use_cases as application
from .infrastructure.integrations import consent
from .infrastructure.persistence import sqlite_store


def start() -> None:
    settings.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    sqlite_store.init()
    if settings.BOT_ENABLED:
        consent.start(settings.DB)


def public_list() -> dict:
    with closing(sqlite3.connect(settings.DB)) as db, db:
        db.execute('BEGIN')
        return sqlite_store.SQLiteViews(db).listing('')


def account(actor: str, private: bool, command: dict | None) -> dict:
    with closing(sqlite3.connect(settings.DB)) as db, db:
        # Notification operations manage their own short-lived transactions.
        if private or command is None or command.get('action') != 'notify':
            db.execute('BEGIN IMMEDIATE')
        return application.account(
            sqlite_store.SQLiteCards(db), sqlite_store.SQLiteViews(db),
            sqlite_store.SQLiteNotifications(db), actor=actor, private=private,
            admin=settings.ADMIN, command=command, now=time.time(),
        )
