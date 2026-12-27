"""Loopback-only preview with a fictional administrator and a disposable database."""
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from litestar.response import Redirect, Response

from . import settings, bootstrap
from .infrastructure.persistence import sqlite_store
from .server import create_app


def preview():
    site = create_app('/projects')

    async def serve(scope, receive, send):
        if scope['type'] != 'http':
            return await site(scope, receive, send)
        headers = [(k, v) for k, v in scope['headers'] if k.lower() not in (b'x-auth-account', b'x-auth-role')]
        if [v for k, v in headers if k == b'host'] != [b'127.0.0.1:18763']:
            response = Response(content='', status_code=403)
        elif scope['path'] == '/':
            response = Redirect('/projects/')
        elif scope['path'].startswith('/gate/'):
            response = Response('В демоверсии используется тестовая учётная запись.', media_type='text/plain')
        else:
            scope['headers'] = headers + [(b'x-auth-account', settings.ADMIN.encode()), (b'x-auth-role', b'center')]
            return await site(scope, receive, send)
        await response.to_asgi_response(app=site, request=None)(scope, receive, send)
    return serve


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        settings.ADMIN = 'G' + 'C' * 55
        settings.ORIGIN = 'http://127.0.0.1:18763'
        settings.DB = str(Path(folder) / 'demo.db')
        settings.CONTACT_DIR = Path(folder)
        settings.GRAPH = Path(folder) / 'graph.json'
        settings.BALANCES = Path(folder) / 'balances.json'
        settings.BALANCES.write_text(json.dumps(
            {'at': time.time(), 'holdings': {settings.ADMIN: [1230000000, 45000000]}}))
        sqlite_store.init()
        bootstrap.bus.start(sqlite_store.launch_worker)
        uvicorn.run(preview(), host='127.0.0.1', port=18763, proxy_headers=False)
