"""Homepage banner rules. No impression or click tracking."""
from ..domain.exceptions import Forbidden, Invalid, Conflict

KINDS = ('news', 'name', 'telegram')
MODES = ('auto', 'show', 'hide')
IDLE = 30 * 60


def check_modes(actor, admin, modes):
    if not actor or actor != admin:
        raise Forbidden
    if not isinstance(modes, dict) or set(modes) != set(KINDS) or any(
            mode not in MODES for mode in modes.values()):
        raise Invalid


def check_dismiss(kind, permanent, visit, current, mode):
    if kind not in KINDS or type(permanent) is not bool or (permanent and kind == 'telegram'):
        raise Invalid
    if mode != 'auto' or visit != current:
        raise Conflict


def select(changes, missing_name, subscribed, dismissed, modes):
    eligible = dict(news=bool(changes), name=missing_name, telegram=not subscribed)
    result = []
    for kind in KINDS:
        mode = modes.get(kind, 'auto')
        if mode == 'hide' or (mode == 'auto' and (not eligible[kind] or kind in dismissed)):
            continue
        banner = dict(kind=kind, test=mode == 'show')
        if kind == 'news':
            banner['changes'] = changes or [dict(action=action, count=count, id=None)
                                           for action, count in [('create', 3), ('note', 5), ('join', 2)]]
        result.append(banner)
    return result
