"""Changes accepted by a project. No persistence or delivery side effects."""
from dataclasses import dataclass
from typing import ClassVar

from .value_objects import ProjectDescription, ProjectId, StellarAddress


@dataclass(frozen=True)
class ProjectEvent:
    project_id: ProjectId
    actor: StellarAddress
    at: float
    kind: ClassVar[str]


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
