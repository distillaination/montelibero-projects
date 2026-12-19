"""Litestar HTTP routes. Only the trusted proxy may set X-Auth-Account."""
import json
import os
import re
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import uvicorn
from litestar import Litestar, Request, Response, get, post
from litestar.exceptions import HTTPException
from litestar.concurrency import sync_to_thread

from . import app as store, consent

FRONTEND = store.BASE / 'frontend'
HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
ASSETS = {
    '': ('index.html', 'text/html'),
    'app.js': ('app.js', 'text/javascript'),
    'style.css': ('style.css', 'text/css'),
    'admin': ('admin.html', 'text/html'),
    'admin/ui.js': ('admin.js', 'text/javascript'),
    'admin/ui.css': ('admin.css', 'text/css'),
}


def identity(request: Request, private: bool) -> str:
    values = request.headers.getall('x-auth-account', [])
    if private and (not store.ADMIN or values != [store.ADMIN]):
        raise HTTPException(status_code=403)
    if len(values) != 1 or not re.fullmatch('G[A-Z2-7]{55}', values[0]):
        raise HTTPException(status_code=401)
    return values[0]


@get(['/' + key for key in ASSETS])
async def asset(request: Request) -> Response:
    key = request.url.path.strip('/').partition('/')[2].rstrip('/')
    if key.startswith('admin'):
        identity(request, True)
    name, mime = ASSETS[key]
    return Response(await sync_to_thread((FRONTEND / name).read_bytes), media_type=mime, headers=HEADERS)


@get('/list', sync_to_thread=True)
def listing() -> Response:
    with closing(sqlite3.connect(store.DB)) as db:
        return Response(store.listing(db, ''), headers=HEADERS)


def account_response(user: str, private: bool, payload: dict | None = None) -> Response:
    with closing(sqlite3.connect(store.DB)) as db:
        if payload is not None:
            if not private and payload.get('action') == 'notify':
                op = payload.get('op')
                if op == 'link':
                    return Response(consent.issue(db, user), headers=HEADERS)
                if op == 'revoke':
                    consent.revoke(db, user)
                elif op != 'status':
                    raise HTTPException(status_code=400)
                return Response(dict(allowed=consent.active(db, user),
                                     telegramKnown=store.telegram_known(user)), headers=HEADERS)
            try:
                status = store.review(db, payload) if private else store.change(db, user, payload)
            except ValueError as exc:
                raise HTTPException(status_code=400) from exc
            if status != 200:
                raise HTTPException(status_code=status)
        store.visit(db, user)
        result = store.dashboard(db) if private else store.listing(db, user)
        return Response(result, headers=HEADERS)


@get(['/account', '/admin/data'])
async def read_account(request: Request) -> Response:
    private = request.url.path.rstrip('/').endswith('/admin/data')
    return await sync_to_thread(account_response, identity(request, private), private)


@post(['/account', '/admin/data'], status_code=200)
async def write_account(request: Request) -> Response:
    private = request.url.path.rstrip('/').endswith('/admin/data')
    user = identity(request, private)
    if request.headers.getall('origin', []) != [store.ORIGIN] or request.content_type[0] != 'application/json':
        raise HTTPException(status_code=403)
    try:
        payload = json.loads(await request.body())
        if not isinstance(payload, dict):
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise HTTPException(status_code=400) from exc
    return await sync_to_thread(account_response, user, private, payload)


def create_app(prefix: str = '/dela') -> Litestar:
    return Litestar(path=prefix, route_handlers=[asset, listing, read_account, write_account],
                    openapi_config=None, request_max_body_size=24000)


if __name__ == '__main__':
    store.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    store.init()
    if os.environ.get('PROJECTS_BOT_USER'):
        consent.start(store.DB)
    Path(store.SOCK).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(store.SOCK)
        os.chmod(store.SOCK, 0o660)
        sock.listen(128)
        config = uvicorn.Config(create_app(), access_log=False, proxy_headers=False)
        uvicorn.Server(config).run(sockets=[sock])
