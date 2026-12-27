"""The project owns membership, proposals, its place on the path, tasks and deletion rights."""
from dataclasses import dataclass

from .events import (ParticipantJoined, ParticipantLeft, PhaseChanged, ProjectCreated,
                     ProjectDeleted, ProjectEvent, ProposalAdded, SourceLinked,
                     SourceUnlinked, TaskAttached, TaskDetached)
from .exceptions import Conflict, Forbidden, RateLimited
from .value_objects import Phase, ProjectDescription, ProjectId, StellarAddress, TaskId, text

# Enough for any real card, small enough to keep the list readable.
MAX_ATTACHED = 50


@dataclass(frozen=True)
class User:
    address: StellarAddress

    def check_submission_limit(self, recent: int) -> None:
        if recent >= 5:
            raise RateLimited

    def check_change_limit(self, recent: int) -> None:
        if recent >= 20:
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


def require_deletable(owner: str, actor: str, has_notes: bool, has_others: bool,
                      has_links: bool = False) -> None:
    """Shared by the aggregate and the public list projection."""
    if actor != owner:
        raise Forbidden
    if has_notes or has_others or has_links:
        raise Conflict


def may_change(actor: str, admin: bool, *responsible: str) -> bool:
    """Phase, links and tasks: whoever is responsible for them or the site administrator."""
    return admin or actor in responsible


@dataclass(frozen=True)
class Link:
    """An earlier card this one grew out of, and who connected them."""
    phase: Phase
    added_by: User


class Project:
    def __init__(self, key: ProjectId, author: User, description: ProjectDescription,
                 created_at: float, participants=(), proposals=(), *, version: int = 0,
                 phase: Phase = Phase(), sources=(), derived=(), tasks=()):
        self.id = key
        self._version = version
        self.author = author
        self.description = description
        self.created_at = created_at
        self._participants = dict.fromkeys(participants)
        self._proposals = dict(proposals)
        self._phase = phase
        self._sources: dict[ProjectId, Link] = dict(sources)
        # Phases of the cards grown out of this one. They own the links.
        self._derived: dict[ProjectId, Phase] = dict(derived)
        self._tasks: dict[TaskId, User] = dict(tasks)
        self._events: list[ProjectEvent] = []
        self._deleted = False

    @classmethod
    def create(cls, key: ProjectId, author: User, description: ProjectDescription,
               now: float, phase: Phase = Phase()) -> 'Project':
        project = cls(key, author, description, now)
        project._events.append(ProjectCreated(key, author.address, now, description))
        project.change_phase(phase, author, now)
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
    def phase(self) -> Phase:
        return self._phase

    @property
    def sources(self) -> tuple[ProjectId, ...]:
        return tuple(self._sources)

    @property
    def tasks(self) -> tuple[TaskId, ...]:
        return tuple(self._tasks)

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

    def _require_change(self, user: User, admin: bool, *responsible: User) -> None:
        if not may_change(user.address.value, admin, *(u.address.value for u in responsible)):
            raise Forbidden

    def change_phase(self, phase: Phase, user: User, now: float, *, admin: bool = False) -> None:
        """Same card, next step: participants, proposals and links stay with it."""
        self._active()
        self._require_change(user, admin, self.author)
        if phase == self._phase:
            return
        if not all(link.phase.precedes(phase) for link in self._sources.values()) or not all(
                phase.precedes(later) for later in self._derived.values()):
            raise Conflict
        self._phase = phase
        self._events.append(PhaseChanged(self.id, user.address, now, phase.value))

    def link(self, source: 'Project', user: User, now: float) -> None:
        self._active()
        if source.id in self._sources:
            return
        if not source.phase.precedes(self._phase) or len(self._sources) >= MAX_ATTACHED:
            raise Conflict
        self._sources[source.id] = Link(source.phase, user)
        self._events.append(SourceLinked(self.id, user.address, now, source.id.value))

    def unlink(self, source: 'Project', user: User, now: float, *, admin: bool = False) -> None:
        self._active()
        link = self._sources.get(source.id)
        if link is None:
            return
        self._require_change(user, admin, link.added_by, self.author, source.author)
        del self._sources[source.id]
        self._events.append(SourceUnlinked(self.id, user.address, now, source.id.value))

    def attach(self, task: TaskId, user: User, now: float) -> None:
        self._active()
        if task in self._tasks:
            return
        if len(self._tasks) >= MAX_ATTACHED:
            raise Conflict
        self._tasks[task] = user
        self._events.append(TaskAttached(self.id, user.address, now, task.value))

    def detach(self, task: TaskId, user: User, now: float, *, admin: bool = False) -> None:
        self._active()
        if task not in self._tasks:
            return
        self._require_change(user, admin, self._tasks[task], self.author)
        del self._tasks[task]
        self._events.append(TaskDetached(self.id, user.address, now, task.value))

    def delete(self, user: User, now: float) -> None:
        self._active()
        require_deletable(self.author.address.value, user.address.value, bool(self._proposals),
                          any(p.user != self.author for p in self._participants),
                          bool(self._derived or self._tasks))
        self._deleted = True
        self._events.append(ProjectDeleted(self.id, user.address, now))
