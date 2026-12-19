"""Use cases run inside the transaction supplied by the caller."""
from ..domain.entities import Project, Proposal, User
from ..domain.exceptions import Conflict, Forbidden, Invalid
from ..domain.value_objects import ProjectDescription, ProjectId, StellarAddress
from .ports import Cards, Notifications, Views


def change(cards: Cards, actor: str, command: dict, now: float) -> None:
    user = User(StellarAddress(actor))
    action = command.get('action')
    if action == 'create':
        description = ProjectDescription(command.get('body'), command.get('benefit', ''))
        user.check_submission_limit(cards.recent(actor, action, now - 60))
        _, event = Project.create(cards.next_id(), user, description, now)
    else:
        project = cards.load(ProjectId(command.get('id')))
        if project is None:
            raise Conflict
        if action == 'participate' and type(command.get('join')) is bool:
            event = project.join(user, now) if command['join'] else project.leave(user, now)
        elif action == 'note':
            proposal = Proposal(user, command.get('body'))
            user.check_submission_limit(cards.recent(actor, action, now - 60))
            event = project.add_proposal(proposal, now)
        elif action == 'delete':
            event = project.delete(user, now)
        else:
            raise Invalid
    if event is not None:
        cards.save(event)


def review(cards: Cards, command: dict) -> None:
    key = ProjectId(command.get('id')).value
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
