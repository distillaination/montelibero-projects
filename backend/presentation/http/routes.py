"""Litestar HTTP routes. Only the trusted proxy may set X-Auth-Account."""
import hashlib
import json
import re
import secrets

from litestar import Litestar, Request, Response, get, post
from litestar.exceptions import HTTPException
from litestar.concurrency import sync_to_thread

from ... import bootstrap as app, settings
from ...domain.value_objects import StellarAddress
from ...domain.exceptions import Conflict, Forbidden, Invalid, RateLimited

FRONTEND = settings.BASE / 'frontend'
HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
ASSETS = {
    '': ('index.html', 'text/html'),
    'app.js': ('app.js', 'text/javascript'),
    'style.css': ('style.css', 'text/css'),
    'profile': ('profile.html', 'text/html'),
    'admin': ('admin.html', 'text/html'),
    'admin/ui.js': ('admin.js', 'text/javascript'),
    'admin/ui.css': ('admin.css', 'text/css'),
}


def identity(request: Request, private: bool) -> str:
    values = request.headers.getall('x-auth-account', [])
    if private and (not settings.ADMIN or values != [settings.ADMIN]):
        raise HTTPException(status_code=403)
    if len(values) != 1:
        raise HTTPException(status_code=401)
    try:
        return StellarAddress(values[0]).value
    except Invalid as exc:
        raise HTTPException(status_code=401) from exc


@get(['/' + key for key in ASSETS])
async def asset(request: Request) -> Response:
    key = request.url.path.strip('/').partition('/')[2].rstrip('/')
    if key == 'profile':
        identity(request, False)
    if key.startswith('admin'):
        identity(request, True)
    name, mime = ASSETS[key]
    return Response(await sync_to_thread((FRONTEND / name).read_bytes), media_type=mime, headers=HEADERS)


@get('/list', sync_to_thread=True)
def listing(request: Request) -> Response:
    response = Response(app.public_list(), headers=HEADERS)
    if request.headers.get('x-projects-guest') == '1' and 'x-auth-account' not in request.headers:
        key = request.cookies.get('projects_guest', '')
        if not re.fullmatch('[a-f0-9]{32}', key):
            key = secrets.token_hex(16)
        app.guest_visit(hashlib.sha256(key.encode()).digest())
        response.set_cookie('projects_guest', key, max_age=86400, path='/projects/list',
                            httponly=True, secure=settings.ORIGIN.startswith('https:'), samesite='lax')
    return response


ERRORS = {Invalid: 400, Forbidden: 403, Conflict: 409, RateLimited: 429}


def account_response(user: str, private: bool, payload: dict | None = None) -> Response:
    try:
        return Response(app.account(user, private, payload), headers=HEADERS)
    except tuple(ERRORS) as exc:
        raise HTTPException(status_code=ERRORS[type(exc)]) from exc


@get(['/account', '/admin/data'])
async def read_account(request: Request) -> Response:
    private = request.url.path.rstrip('/').endswith('/admin/data')
    user = identity(request, private)
    if request.query_params.get('monitor') == '1':
        if not private:
            raise HTTPException(status_code=403)
        try:
            result = await sync_to_thread(app.monitor, user, request.query_params.get('correlation_id'))
            return Response(result, headers=HEADERS)
        except (Invalid, Forbidden) as exc:
            raise HTTPException(status_code=ERRORS[type(exc)]) from exc
    return await sync_to_thread(account_response, user, private)


@post(['/account', '/admin/data'], status_code=200)
async def write_account(request: Request) -> Response:
    private = request.url.path.rstrip('/').endswith('/admin/data')
    user = identity(request, private)
    if request.headers.getall('origin', []) != [settings.ORIGIN] or request.content_type[0] != 'application/json':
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
