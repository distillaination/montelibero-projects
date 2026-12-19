"""Loopback-only preview with a fictional administrator and a disposable database."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
import app

class Preview(app.Handler):
    def handle_app(self):
        if self.headers.get('Host') != '127.0.0.1:18763':
            return self.reply(403, {})
        if self.path == '/':
            self.send_response(302)
            self.send_header('Location', '/projects/')
            self.end_headers()
            return
        if self.path.startswith('/gate/'):
            return self.reply(200, 'В демоверсии вход заменён тестовой учётной записью.'.encode(), 'text/plain')
        self.path = self.path.replace('/projects/', '/dela/', 1)
        del self.headers['X-Auth-Account']
        self.headers['X-Auth-Account'] = app.ADMIN
        super().handle_app()

    do_GET = do_POST = handle_app

if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        app.ADMIN = 'G' + 'C' * 55
        app.ORIGIN = 'http://127.0.0.1:18763'
        app.DB = str(Path(folder) / 'demo.db')
        app.CONTACT_DIR = Path(folder)
        app.GRAPH = Path(folder) / 'graph.json'
        app.init()
        with ThreadingHTTPServer(('127.0.0.1', 18763), Preview) as server:
            print(app.ORIGIN + '/projects/', flush=True)
            server.serve_forever()
