"""Use cases. The caller supplies the repositories and the current time."""
from .domain import Conflict, Forbidden, Invalid, card_id, check_quota, text
from .ports import Cards, Notifications, Views


def change(cards: Cards, actor: str, command: dict, now: float) -> None:
    action = command.get('action')
    if action == 'create':
        body = text(command.get('body'), 2000)
        benefit = text(command.get('benefit', ''), 1000, optional=True)
        check_quota(cards.recent(actor, action, now - 60))
        key = cards.create(actor, body, benefit, int(now))
        if key is None:
            return
    else:
        key = card_id(command.get('id'))
        card = cards.card(key)
        if card is None:
            raise Conflict
        if action == 'participate' and type(command.get('join')) is bool:
            join = command['join']
            if not cards.participate(key, actor, join):
                return
            action = 'join' if join else 'leave'
        elif action == 'note':
            body = text(command.get('body'), 1000)
            check_quota(cards.recent(actor, action, now - 60))
            if not cards.note(key, actor, body, int(now)):
                return
        elif action == 'delete':
            card.require_deletable(actor)
            cards.delete(key)
        else:
            raise Invalid
    cards.record(actor, action, key, now)


def review(cards: Cards, command: dict) -> None:
    key = card_id(command.get('id'))
    if type(command.get('reviewed')) is not bool:
        raise Invalid
    version = cards.version(key)
    if version is None or command.get('updated') != version:
        raise Conflict
    cards.mark(key, version, command['reviewed'])


def account(cards: Cards, views: Views, notifications: Notifications, *,
            actor: str, admin: str | None, private: bool, command: dict | None,
            now: float) -> dict:
    if not actor or (private and actor != admin):
        raise Forbidden
    if command is not None:
        if private:
            review(cards, command)
        elif command.get('action') == 'notify':
            operation = command.get('op')
            if operation == 'link':
                return notifications.issue(actor)
            if operation == 'revoke':
                notifications.revoke(actor)
            elif operation != 'status':
                raise Invalid
            return notifications.status(actor)
        else:
            change(cards, actor, command, now)
    views.visit(actor, now)
    return views.dashboard() if private else views.listing(actor)
