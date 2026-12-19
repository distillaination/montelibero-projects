"""Loopback-only preview with a fictional administrator and a disposable database."""
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from litestar.response import Redirect, Response

from . import app
from .server import create_app


def preview():
    site = create_app('/projects')

    async def serve(scope, receive, send):
        if scope['type'] != 'http':
            return await site(scope, receive, send)
        headers = [(k, v) for k, v in scope['headers'] if k.lower() != b'x-auth-account']
        if [v for k, v in headers if k == b'host'] != [b'127.0.0.1:18763']:
            response = Response(content='', status_code=403)
        elif scope['path'] == '/':
            response = Redirect('/projects/')
        elif scope['path'].startswith('/gate/'):
            response = Response('В демоверсии используется тестовая учётная запись.', media_type='text/plain')
        else:
            scope['headers'] = headers + [(b'x-auth-account', app.ADMIN.encode())]
            return await site(scope, receive, send)
        await response.to_asgi_response(app=site, request=None)(scope, receive, send)
    return serve


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        app.ADMIN = 'G' + 'C' * 55
        app.ORIGIN = 'http://127.0.0.1:18763'
        app.DB = str(Path(folder) / 'demo.db')
        app.CONTACT_DIR = Path(folder)
        app.GRAPH = Path(folder) / 'graph.json'
        app.init()
        uvicorn.run(preview(), host='127.0.0.1', port=18763, proxy_headers=False)
