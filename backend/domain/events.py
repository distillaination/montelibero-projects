"""Changes accepted by a project. No persistence or delivery side effects."""
from dataclasses import dataclass, field
from typing import ClassVar
from uuid import UUID, uuid4

from .value_objects import ProjectDescription, ProjectId, StellarAddress


@dataclass(frozen=True)
class ProjectEvent:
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


class ProjectDeleted(ProjectEvent):
    kind = 'delete'
