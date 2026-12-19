"""Use cases run inside the transaction supplied by the caller."""
from ..domain.entities import Project, Proposal, User
from ..domain.exceptions import Conflict, Forbidden, Invalid
from ..domain.value_objects import ProjectDescription, ProjectId, StellarAddress
from .ports import ProjectRepository, Reviews, Notifications, Views, UnitOfWork


def change(projects: ProjectRepository, actor: str, command: dict, now: float) -> None:
    user = User(StellarAddress(actor))
    action = command.get('action')
    if action == 'create':
        description = ProjectDescription(command.get('body'), command.get('benefit', ''))
        user.check_submission_limit(projects.recent(actor, action, now - 60))
        project = Project.create(projects.next_id(), user, description, now)
    else:
        project = projects.get(ProjectId(command.get('id')))
        if project is None:
            raise Conflict
        if action == 'participate' and type(command.get('join')) is bool:
            if command['join']:
                project.join(user, now)
            else:
                project.leave(user, now)
        elif action == 'note':
            proposal = Proposal(user, command.get('body'))
            user.check_submission_limit(projects.recent(actor, action, now - 60))
            project.add_proposal(proposal, now)
        elif action == 'delete':
            project.delete(user, now)
        else:
            raise Invalid
    if project.pending_events:
        projects.save(project)


def review(reviews: Reviews, command: dict) -> None:
    key = ProjectId(command.get('id')).value
    if type(command.get('reviewed')) is not bool:
        raise Invalid
    version = reviews.version(key)
    if version is None or command.get('updated') != version:
        raise Conflict
    reviews.mark(key, version, command['reviewed'])


def account(uow: UnitOfWork, reviews: Reviews, views: Views, notifications: Notifications, *,
            actor: str, admin: str | None, private: bool, command: dict | None,
            now: float) -> dict:
    if not actor or (private and actor != admin):
        raise Forbidden
    if not private and command is not None and command.get('action') == 'notify':
        operation = command.get('op')
        if operation == 'link':
            return notifications.issue(actor)
        if operation == 'revoke':
            notifications.revoke(actor)
        elif operation != 'status':
            raise Invalid
        return notifications.status(actor)
    with uow as transaction:
        if command is not None:
            if private:
                review(reviews, command)
            else:
                change(transaction.projects, actor, command, now)
        views.visit(actor, now)
        result = views.dashboard() if private else views.listing(actor)
        transaction.commit()
        return result
