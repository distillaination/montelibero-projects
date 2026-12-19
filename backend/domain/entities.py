"""The project owns membership, proposals and deletion rights."""
from dataclasses import dataclass

from .events import (ParticipantJoined, ParticipantLeft, ProjectCreated,
                     ProjectDeleted, ProjectEvent, ProposalAdded)
from .exceptions import Conflict, Forbidden, RateLimited
from .value_objects import ProjectDescription, ProjectId, StellarAddress, text


@dataclass(frozen=True)
class User:
    address: StellarAddress

    def check_submission_limit(self, recent: int) -> None:
        if recent >= 5:
            raise RateLimited


@dataclass(frozen=True)
class Participation:
    user: User


@dataclass(frozen=True)
class Proposal:
    author: User
    body: str

    def __post_init__(self):
        object.__setattr__(self, 'body', text(self.body, 1000))


def require_deletable(owner: str, actor: str, has_notes: bool, has_others: bool) -> None:
    """Shared by the aggregate and the public list projection."""
    if actor != owner:
        raise Forbidden
    if has_notes or has_others:
        raise Conflict


class Project:
    def __init__(self, key: ProjectId, author: User, description: ProjectDescription,
                 created_at: float, participants=(), proposals=(), *, version: int = 0):
        self.id = key
        self._version = version
        self.author = author
        self.description = description
        self.created_at = created_at
        self._participants = dict.fromkeys(participants)
        self._proposals = dict(proposals)
        self._events: list[ProjectEvent] = []
        self._deleted = False

    @classmethod
    def create(cls, key: ProjectId, author: User, description: ProjectDescription,
               now: float) -> 'Project':
        project = cls(key, author, description, now)
        project._events.append(ProjectCreated(key, author.address, now, description))
        return project

    @property
    def pending_events(self) -> tuple[ProjectEvent, ...]:
        return tuple(self._events)

    @property
    def version(self) -> int:
        """Revision confirmed by the last successful commit."""
        return self._version

    def acknowledge(self, count: int) -> None:
        self._version += 1
        del self._events[:count]

    @property
    def participants(self) -> tuple[Participation, ...]:
        return tuple(self._participants)

    @property
    def proposals(self) -> tuple[tuple[Proposal, float], ...]:
        return tuple(self._proposals.items())

    @property
    def deleted(self) -> bool:
        return self._deleted

    def _active(self) -> None:
        if self._deleted:
            raise Conflict

    def join(self, user: User, now: float) -> None:
        self._active()
        member = Participation(user)
        if member in self._participants:
            return
        self._participants[member] = None
        self._events.append(ParticipantJoined(self.id, user.address, now))

    def leave(self, user: User, now: float) -> None:
        self._active()
        member = Participation(user)
        if member not in self._participants:
            return
        del self._participants[member]
        self._events.append(ParticipantLeft(self.id, user.address, now))

    def add_proposal(self, proposal: Proposal, now: float) -> None:
        self._active()
        if proposal in self._proposals:
            return
        self._proposals[proposal] = now
        self._events.append(ProposalAdded(self.id, proposal.author.address, now, proposal.body))

    def delete(self, user: User, now: float) -> None:
        self._active()
        require_deletable(self.author.address.value, user.address.value, bool(self._proposals),
                          any(p.user != self.author for p in self._participants))
        self._deleted = True
        self._events.append(ProjectDeleted(self.id, user.address, now))
