"""The project owns membership, proposals and deletion rights."""
from dataclasses import dataclass

from .events import (ParticipantJoined, ParticipantLeft, ProjectCreated,
                     ProjectDeleted, ProposalAdded)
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
                 participants=(), proposals=()):
        self.id = key
        self.author = author
        self.description = description
        self._participants = set(participants)
        self._proposals = set(proposals)
        self._deleted = False

    @classmethod
    def create(cls, key: ProjectId, author: User, description: ProjectDescription,
               now: float) -> tuple['Project', ProjectCreated]:
        return cls(key, author, description), ProjectCreated(key, author.address, now, description)

    def _active(self) -> None:
        if self._deleted:
            raise Conflict

    def join(self, user: User, now: float) -> ParticipantJoined | None:
        self._active()
        member = Participation(user)
        if member in self._participants:
            return None
        self._participants.add(member)
        return ParticipantJoined(self.id, user.address, now)

    def leave(self, user: User, now: float) -> ParticipantLeft | None:
        self._active()
        member = Participation(user)
        if member not in self._participants:
            return None
        self._participants.remove(member)
        return ParticipantLeft(self.id, user.address, now)

    def add_proposal(self, proposal: Proposal, now: float) -> ProposalAdded | None:
        self._active()
        if proposal in self._proposals:
            return None
        self._proposals.add(proposal)
        return ProposalAdded(self.id, proposal.author.address, now, proposal.body)

    def delete(self, user: User, now: float) -> ProjectDeleted:
        self._active()
        require_deletable(self.author.address.value, user.address.value, bool(self._proposals),
                          any(p.user != self.author for p in self._participants))
        self._deleted = True
        return ProjectDeleted(self.id, user.address, now)
