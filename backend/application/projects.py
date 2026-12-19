"""Projects own participation, proposals, deletion and submission limits."""
from dataclasses import dataclass, field
from typing import Protocol

from ..domain.entities import Project, Proposal, User
from ..domain.exceptions import Conflict, Invalid
from ..domain.value_objects import ProjectDescription, ProjectId, text
from .ports import CommandBus, CommandMessage


class ProjectRepository(Protocol):
    def get(self, key: ProjectId) -> Project | None: ...
    def next_id(self) -> ProjectId: ...
    def recent(self, actor: str, kind: str, since: float) -> int: ...
    def save(self, project: Project) -> None: ...


class UnitOfWork(Protocol):
    projects: ProjectRepository

    def visit(self, actor: str, at: float) -> None: ...
    def __enter__(self) -> 'UnitOfWork': ...
    def __exit__(self, exc_type, exc, tb) -> None: ...
    def commit(self) -> None: ...


class ProjectList(Protocol):
    def listing(self, actor: str) -> dict: ...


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
class ListProjects:
    pass


ProjectCommand = CreateProject | JoinProject | LeaveProject | AddProposal | DeleteProject


def list_projects(models: ProjectList, actor: str) -> dict:
    return models.listing(actor)


@dataclass(frozen=True)
class ProjectHandlers:
    uow: UnitOfWork
    user: User
    now: float

    def register(self, commands: CommandBus) -> None:
        commands.register(CreateProject, self.create)
        commands.register(JoinProject, self.join)
        commands.register(LeaveProject, self.leave)
        commands.register(AddProposal, self.propose)
        commands.register(DeleteProject, self.delete)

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
