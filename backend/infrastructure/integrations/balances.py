"""LABR and MTLRECT holdings published by an external collector. This service never queries the network."""
import json

from ... import settings

_last: tuple[float, dict[str, tuple[int, int]]] | None = None


def load() -> tuple[float, dict[str, tuple[int, int]]] | None:
    """Snapshot time and amounts in stroops. Keep the last valid snapshot while the file is unavailable."""
    global _last
    if settings.BALANCES is None:
        return None
    try:
        data = json.loads(settings.BALANCES.read_bytes())
        _last = float(data['at']), {account: (int(labr), int(mtlrect))
                                    for account, (labr, mtlrect) in data['holdings'].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return _last
