"""Compose the three contexts and coordinate the HTTP account workflow."""
from dataclasses import dataclass
from typing import Protocol

from ..domain.entities import User
from ..domain.exceptions import Forbidden, Invalid
from ..domain.value_objects import StellarAddress
from . import moderation, notifications, projects, users
from .moderation import AdminDashboard, ReviewProject, Reviews
from .notifications import (IssueNotificationLink, NotificationCommand, NotificationHandlers, Notifications,
                            NotificationStatus, RevokeNotifications)
from .ports import CommandBus
from .projects import (AddProposal, AttachTask, ChangePhase, CreateProject, DeleteProject, DetachTask,
                       JoinProject, LeaveProject, LinkSource, ListProjects, ProjectCommand, UnlinkSource)


class UnitOfWork(projects.UnitOfWork, Protocol):
    def identify(self, actor: str, now: float) -> users.LocalUser: ...
    def visit(self, actor: str, at: float) -> None: ...


class ReadModels(projects.ProjectList, moderation.Dashboard, notifications.NotificationSettings, Protocol):
    """The combined HTTP response adapter implements three independent read ports."""


Query = ListProjects | AdminDashboard | NotificationStatus
Command = ProjectCommand | ReviewProject | NotificationCommand


@dataclass(frozen=True)
class QueryHandlers:
    models: ReadModels
    actor: str
    admin: str | None

    def execute(self, query: Query) -> dict:
        if isinstance(query, ListProjects):
            return projects.list_projects(self.models, self.actor)
        if isinstance(query, AdminDashboard):
            return moderation.dashboard(self.models, self.actor, self.admin)
        if isinstance(query, NotificationStatus):
            return notifications.status(self.models, self.actor)
        raise Invalid


@dataclass(frozen=True)
class Handlers:
    uow: UnitOfWork
    reviews: Reviews
    notifications: Notifications
    user: User
    admin: str | None
    now: float

    def bus(self) -> CommandBus:
        commands = CommandBus()
        actor = self.user.address.value
        projects.ProjectHandlers(self.uow, self.user, self.now, actor == self.admin).register(commands)
        moderation.ModerationHandlers(self.reviews, actor, self.admin).register(commands)
        return commands


def account(uow: UnitOfWork, reviews: Reviews, models: ReadModels, notifications: Notifications, *,
            actor: str, admin: str | None, private: bool, command: Command | NotificationStatus | None,
            now: float) -> dict:
    if not actor or (private and actor != admin):
        raise Forbidden
    if command is not None and private != isinstance(command, ReviewProject):
        raise Forbidden
    user = User(StellarAddress(actor))
    queries = QueryHandlers(models, actor, admin)
    if isinstance(command, (NotificationStatus, IssueNotificationLink, RevokeNotifications)):
        with uow as transaction:
            current = transaction.identify(actor, now)
            transaction.visit(actor, now)
            transaction.commit()
        if isinstance(command, NotificationStatus):
            return queries.execute(command)
        bus = CommandBus()
        notification_handlers = NotificationHandlers(notifications, current.user_id)
        notification_handlers.register(bus)
        result = bus.dispatch(command)
        if isinstance(command, IssueNotificationLink):
            return result
        return queries.execute(NotificationStatus())
    with uow as transaction:
        current = transaction.identify(actor, now)
        if command is not None:
            Handlers(transaction, reviews, notifications, user, admin, now).bus().dispatch(command)
        transaction.visit(actor, now)
        transaction.commit()
    result = queries.execute(AdminDashboard() if private else ListProjects())
    if not private:
        result['profile'] = dict(userId=str(current.user_id), status=current.status.value,
                                 registeredAt=current.registered_at, lastSeenAt=now)
    return result
