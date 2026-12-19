"""Production entry point for the Unix socket service."""
import os
import socket
from pathlib import Path

import uvicorn

from . import bootstrap, settings
from .presentation.http.routes import create_app


if __name__ == '__main__':
    bootstrap.start()
    Path(settings.SOCK).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(settings.SOCK)
        os.chmod(settings.SOCK, 0o660)
        sock.listen(128)
        config = uvicorn.Config(create_app(), access_log=False, proxy_headers=False)
        uvicorn.Server(config).run(sockets=[sock])
