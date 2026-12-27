"""Projects own participation, proposals, the path, tasks, deletion and submission limits."""
from dataclasses import dataclass, field
from typing import Protocol

from ..domain.entities import Project, Proposal, User
from ..domain.exceptions import Conflict, Invalid
from ..domain.value_objects import Phase, ProjectDescription, ProjectId, TaskId, text
from .ports import CommandBus, CommandMessage


class ProjectRepository(Protocol):
    def get(self, key: ProjectId) -> Project | None: ...
    def find(self, author: str, body: str) -> Project | None: ...
    def next_id(self) -> ProjectId: ...
    def recent(self, actor: str, kind: str, since: float) -> int: ...
    def save(self, project: Project) -> None: ...


class UnitOfWork(Protocol):
    projects: ProjectRepository

    def __enter__(self) -> 'UnitOfWork': ...
    def __exit__(self, exc_type, exc, tb) -> None: ...
    def commit(self) -> None: ...


class ProjectList(Protocol):
    def listing(self, actor: str) -> dict: ...


@dataclass(frozen=True)
class CreateProject(CommandMessage):
    description: ProjectDescription
    phase: Phase = field(default=Phase(), kw_only=True)
    # The new card grows out of `source`, or `target` grows out of the new card.
    source: ProjectId | None = field(default=None, kw_only=True)
    target: ProjectId | None = field(default=None, kw_only=True)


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
class ChangePhase(ExistingProjectCommand):
    phase: Phase


@dataclass(frozen=True)
class LinkSource(ExistingProjectCommand):
    source: ProjectId


@dataclass(frozen=True)
class UnlinkSource(ExistingProjectCommand):
    source: ProjectId


@dataclass(frozen=True)
class AttachTask(ExistingProjectCommand):
    task: TaskId


@dataclass(frozen=True)
class DetachTask(ExistingProjectCommand):
    task: TaskId


@dataclass(frozen=True)
class DeleteProject(ExistingProjectCommand):
    pass


@dataclass(frozen=True)
class ListProjects:
    pass


ProjectCommand = (CreateProject | JoinProject | LeaveProject | AddProposal | ChangePhase | LinkSource
                  | UnlinkSource | AttachTask | DetachTask | DeleteProject)


def list_projects(models: ProjectList, actor: str) -> dict:
    return models.listing(actor)


@dataclass(frozen=True)
class ProjectHandlers:
    uow: UnitOfWork
    user: User
    now: float
    admin: bool = False

    def register(self, commands: CommandBus) -> None:
        commands.register(CreateProject, self.create)
        commands.register(JoinProject, self.join)
        commands.register(LeaveProject, self.leave)
        commands.register(AddProposal, self.propose)
        commands.register(ChangePhase, self.change_phase)
        commands.register(LinkSource, self.link)
        commands.register(UnlinkSource, self.unlink)
        commands.register(AttachTask, self.attach)
        commands.register(DetachTask, self.detach)
        commands.register(DeleteProject, self.delete)

    def _get(self, command: ExistingProjectCommand) -> Project:
        project = self.uow.projects.get(command.project_id)
        if project is None or (command.expected_version is not None
                               and command.expected_version != project.version):
            raise Conflict
        return project

    def _related(self, key: ProjectId) -> Project:
        project = self.uow.projects.get(key)
        if project is None:
            raise Conflict
        return project

    def _changing(self, command: ExistingProjectCommand) -> Project:
        """Phase, links and tasks share one limit."""
        project = self._get(command)
        count = self.uow.projects.recent(self.user.address.value, 'change', self.now - 60)
        self.user.check_change_limit(count)
        return project

    def _save(self, project: Project) -> None:
        if project.pending_events:
            self.uow.projects.save(project)

    def _check_limit(self, kind: str) -> None:
        count = self.uow.projects.recent(self.user.address.value, kind, self.now - 60)
        self.user.check_submission_limit(count)

    def create(self, command: CreateProject) -> None:
        self._check_limit('create')
        source = command.source and self._related(command.source)
        target = command.target and self._related(command.target)
        known = self.uow.projects.find(self.user.address.value, command.description.body)
        if known:
            # A repeated request changes nothing. The same text elsewhere on the path is a mistake.
            if (known.phase != command.phase or source and source.id not in known.sources
                    or target and known.id not in target.sources):
                raise Conflict
            return
        project = Project.create(self.uow.projects.next_id(), self.user, command.description,
                                 self.now, command.phase)
        if source:
            project.link(source, self.user, self.now)
        self._save(project)
        if target:
            target.link(project, self.user, self.now)
            self._save(target)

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

    def change_phase(self, command: ChangePhase) -> None:
        project = self._changing(command)
        project.change_phase(command.phase, self.user, self.now, admin=self.admin)
        self._save(project)

    def link(self, command: LinkSource) -> None:
        project = self._changing(command)
        project.link(self._related(command.source), self.user, self.now)
        self._save(project)

    def unlink(self, command: UnlinkSource) -> None:
        project = self._changing(command)
        project.unlink(self._related(command.source), self.user, self.now, admin=self.admin)
        self._save(project)

    def attach(self, command: AttachTask) -> None:
        project = self._changing(command)
        project.attach(command.task, self.user, self.now)
        self._save(project)

    def detach(self, command: DetachTask) -> None:
        project = self._changing(command)
        project.detach(command.task, self.user, self.now, admin=self.admin)
        self._save(project)

    def delete(self, command: DeleteProject) -> None:
        project = self._get(command)
        project.delete(self.user, self.now)
        self._save(project)
