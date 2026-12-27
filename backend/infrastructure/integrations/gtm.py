"""Client of the task manager gateway. The gateway keeps the API key and all task permissions."""
import http.client
import json
import socket

from ... import settings
from ...domain.exceptions import RateLimited, Unavailable


class _Connection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(settings.GTM_SOCKET)


def _call(operation: str, **fields) -> dict:
    if not settings.GTM_SOCKET:
        raise Unavailable
    connection = _Connection('gtm', timeout=20)
    try:
        connection.request('POST', '/' + operation, json.dumps(fields), {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + settings.GTM_TOKEN.read_text().strip()})
        response = connection.getresponse()
        result = json.loads(response.read(2**20))
        if response.status == 429:
            raise RateLimited
        if response.status != 200 or not isinstance(result, dict):
            raise Unavailable
        return result
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Unavailable from exc
    finally:
        connection.close()


def exists(task: int) -> bool:
    """False only for a number the task manager does not have. An outage must not block attaching."""
    try:
        return _call('exists', task=task).get('exists') is not False
    except (Unavailable, RateLimited):
        return True


def statuses(tasks: list[int]) -> dict[str, str]:
    """Tasks visible to the gateway. The others stay without a status."""
    if not tasks:
        return {}
    try:
        found = _call('statuses', tasks=tasks).get('statuses')
    except (Unavailable, RateLimited):
        return {}
    return {key: value for key, value in found.items() if isinstance(value, str)} \
        if isinstance(found, dict) else {}


def create(card: int, body: str, benefit: str, account: str) -> int:
    """Repeated calls for one card return the same open task."""
    task = _call('create', card=card, body=body, benefit=benefit, account=account).get('task')
    if type(task) is not int:
        raise Unavailable
    return task
