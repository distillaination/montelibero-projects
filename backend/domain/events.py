"""Changes accepted by a project. No persistence or delivery side effects."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import ClassVar
from uuid import UUID, uuid4

from .value_objects import ProjectDescription, ProjectId, StellarAddress


_parent: ContextVar[tuple[UUID, UUID] | None] = ContextVar('project_message', default=None)


@contextmanager
def message_scope(correlation_id: UUID, message_id: UUID):
    token = _parent.set((correlation_id, message_id))
    try:
        yield
    finally:
        _parent.reset(token)


def _correlation() -> UUID:
    parent = _parent.get()
    return parent[0] if parent else uuid4()


def _cause() -> UUID | None:
    parent = _parent.get()
    return parent[1] if parent else None


@dataclass(frozen=True, kw_only=True)
class MessageTrace:
    correlation_id: UUID = field(default_factory=_correlation, compare=False)
    causation_id: UUID | None = field(default_factory=_cause, compare=False)


@dataclass(frozen=True)
class ProjectEvent(MessageTrace):
    schema_version: ClassVar[int] = 1
    project_id: ProjectId
    actor: StellarAddress
    at: float
    kind: ClassVar[str]
    # Preserve positional constructors and existing domain value comparisons.
    event_id: UUID = field(default_factory=uuid4, kw_only=True, compare=False)


@dataclass(frozen=True)
class ProjectCreated(ProjectEvent):
    description: ProjectDescription
    kind = 'create'


class ParticipantJoined(ProjectEvent):
    kind = 'join'


class ParticipantLeft(ProjectEvent):
    kind = 'leave'


@dataclass(frozen=True)
class ProposalAdded(ProjectEvent):
    body: str
    kind = 'note'


@dataclass(frozen=True)
class PhaseChanged(ProjectEvent):
    phase: str
    kind = 'phase'


@dataclass(frozen=True)
class SourceLinked(ProjectEvent):
    source: int
    kind = 'link'


@dataclass(frozen=True)
class SourceUnlinked(ProjectEvent):
    source: int
    kind = 'unlink'


@dataclass(frozen=True)
class TaskAttached(ProjectEvent):
    task: int
    kind = 'attach'


@dataclass(frozen=True)
class TaskDetached(ProjectEvent):
    task: int
    kind = 'detach'


class ProjectDeleted(ProjectEvent):
    kind = 'delete'
