import os
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get('PROJECTS_DATA', BASE / 'data'))
DB = str(DATA / 'list.db')
SOCK = os.environ.get('PROJECTS_SOCKET', str(DATA / 'http.sock'))
GRAPH = Path(os.environ.get('PROJECTS_GRAPH', DATA / 'graph.json'))
ORIGIN = os.environ.get('PROJECTS_ORIGIN', 'http://127.0.0.1:18763')
ADMIN = os.environ.get('PROJECTS_ADMIN') or None

CONTACT_DIR=Path(os.environ.get('PROJECTS_CONTACTS', DATA / 'contacts'))
BOT_ENABLED = bool(os.environ.get('PROJECTS_BOT_USER'))
