"""Typed commands, request-scoped handlers and transaction boundaries."""
from dataclasses import dataclass, field

from ..domain.entities import Project, Proposal, User
from ..domain.exceptions import Conflict, Forbidden, Invalid
from ..domain.value_objects import ProjectDescription, ProjectId, StellarAddress, text
from .ports import CommandBus, CommandMessage, Reviews, Notifications, ReadModels, UnitOfWork


@dataclass(frozen=True)
class CreateProject(CommandMessage):
    description: ProjectDescription


@dataclass(frozen=True)
class ExistingProjectCommand(CommandMessage):
    project_id: ProjectId
    expected_version: int | None = field(default=None, kw_only=True)

    def __post_init__(self):
        value = self.expected_version
        if value is not None and (type(value) is not int or not 0 < value < 2**63):
            raise Invalid


@dataclass(frozen=True)
class JoinProject(ExistingProjectCommand):
    pass


@dataclass(frozen=True)
class LeaveProject(ExistingProjectCommand):
    pass


@dataclass(frozen=True)
class AddProposal(ExistingProjectCommand):
    body: str

    def __post_init__(self):
        super().__post_init__()
        object.__setattr__(self, 'body', text(self.body, 1000))


@dataclass(frozen=True)
class DeleteProject(ExistingProjectCommand):
    pass


@dataclass(frozen=True)
class ReviewProject(ExistingProjectCommand):
    updated: float
    reviewed: bool

    def __post_init__(self):
        super().__post_init__()
        if type(self.reviewed) is not bool:
            raise Invalid
        if type(self.updated) not in (int, float):
            raise Conflict


@dataclass(frozen=True)
class IssueNotificationLink(CommandMessage):
    pass


@dataclass(frozen=True)
class RevokeNotifications(CommandMessage):
    pass


@dataclass(frozen=True)
class NotificationStatus:
    """Read-only query."""


@dataclass(frozen=True)
class ListProjects:
    pass


@dataclass(frozen=True)
class AdminDashboard:
    pass


Query = ListProjects | AdminDashboard | NotificationStatus


@dataclass(frozen=True)
class QueryHandlers:
    models: ReadModels
    actor: str
    admin: str | None

    def execute(self, query: Query) -> dict:
        if isinstance(query, ListProjects):
            return self.models.listing(self.actor)
        if not self.actor:
            raise Forbidden
        if isinstance(query, AdminDashboard):
            if self.actor != self.admin:
                raise Forbidden
            return self.models.dashboard()
        if isinstance(query, NotificationStatus):
            return self.models.status(self.actor)
        raise Invalid


ProjectCommand = CreateProject | JoinProject | LeaveProject | AddProposal | DeleteProject
NotificationCommand = IssueNotificationLink | RevokeNotifications
Command = ProjectCommand | ReviewProject | NotificationCommand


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
        commands.register(CreateProject, self.create)
        commands.register(JoinProject, self.join)
        commands.register(LeaveProject, self.leave)
        commands.register(AddProposal, self.propose)
        commands.register(DeleteProject, self.delete)
        commands.register(ReviewProject, self.review)
        commands.register(IssueNotificationLink, self.issue)
        commands.register(RevokeNotifications, self.revoke)
        return commands

    def _get(self, command: ExistingProjectCommand) -> Project:
        project = self.uow.projects.get(command.project_id)
        if project is None or (command.expected_version is not None
                               and command.expected_version != project.version):
            raise Conflict
        return project

    def _save(self, project: Project) -> None:
        if project.pending_events:
            self.uow.projects.save(project)

    def _check_limit(self, kind: str) -> None:
        count = self.uow.projects.recent(self.user.address.value, kind, self.now - 60)
        self.user.check_submission_limit(count)

    def create(self, command: CreateProject) -> None:
        self._check_limit('create')
        self._save(Project.create(self.uow.projects.next_id(), self.user, command.description, self.now))

    def join(self, command: JoinProject) -> None:
        project = self._get(command)
        project.join(self.user, self.now)
        self._save(project)

    def leave(self, command: LeaveProject) -> None:
        project = self._get(command)
        project.leave(self.user, self.now)
        self._save(project)

    def propose(self, command: AddProposal) -> None:
        project = self._get(command)
        self._check_limit('note')
        project.add_proposal(Proposal(self.user, command.body), self.now)
        self._save(project)

    def delete(self, command: DeleteProject) -> None:
        project = self._get(command)
        project.delete(self.user, self.now)
        self._save(project)

    def review(self, command: ReviewProject) -> None:
        if self.user.address.value != self.admin:
            raise Forbidden
        if command.expected_version is not None:
            self._get(command)
        key = command.project_id.value
        version = self.reviews.version(key)
        if version is None or command.updated != version:
            raise Conflict
        self.reviews.mark(key, version, command.reviewed)

    def issue(self, command: IssueNotificationLink) -> dict:
        return self.notifications.issue(self.user.address.value)

    def revoke(self, command: RevokeNotifications) -> None:
        self.notifications.revoke(self.user.address.value)


def account(uow: UnitOfWork, reviews: Reviews, models: ReadModels, notifications: Notifications, *,
            actor: str, admin: str | None, private: bool, command: Command | NotificationStatus | None,
            now: float) -> dict:
    if not actor or (private and actor != admin):
        raise Forbidden
    if command is not None and private != isinstance(command, ReviewProject):
        raise Forbidden
    user = User(StellarAddress(actor))
    queries = QueryHandlers(models, actor, admin)
    if isinstance(command, NotificationStatus):
        return queries.execute(command)
    if isinstance(command, NotificationCommand):
        # The notification adapter owns its short-lived transactions.
        result = Handlers(uow, reviews, notifications, user, admin, now).bus().dispatch(command)
        if isinstance(command, IssueNotificationLink):
            return result
        return queries.execute(NotificationStatus())
    with uow as transaction:
        if command is not None:
            Handlers(transaction, reviews, notifications, user, admin, now).bus().dispatch(command)
        transaction.visit(actor, now)
        transaction.commit()
    return queries.execute(AdminDashboard() if private else ListProjects())
