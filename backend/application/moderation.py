"""Moderation checks permissions and the exact revision under review."""
from dataclasses import dataclass, field
from typing import Protocol

from ..domain.exceptions import Conflict, Forbidden, Invalid
from ..domain.value_objects import ProjectId
from .ports import CommandBus, CommandMessage


class Reviews(Protocol):
    def revision(self, key: int) -> tuple[int, float] | None: ...
    def mark(self, key: int, updated: float, reviewed: bool) -> None: ...


class Dashboard(Protocol):
    def dashboard(self) -> dict: ...


@dataclass(frozen=True)
class ReviewProject(CommandMessage):
    project_id: ProjectId
    updated: float
    reviewed: bool
    expected_version: int | None = field(default=None, kw_only=True)

    def __post_init__(self):
        if type(self.reviewed) is not bool:
            raise Invalid
        if type(self.updated) not in (int, float):
            raise Conflict
        version = self.expected_version
        if version is not None and (type(version) is not int or not 0 < version < 2**63):
            raise Invalid


@dataclass(frozen=True)
class AdminDashboard:
    pass


def require_admin(actor: str, admin: str | None) -> None:
    if not actor or actor != admin:
        raise Forbidden


def dashboard(models: Dashboard, actor: str, admin: str | None) -> dict:
    require_admin(actor, admin)
    return models.dashboard()


@dataclass(frozen=True)
class ModerationHandlers:
    reviews: Reviews
    actor: str
    admin: str | None

    def register(self, commands: CommandBus) -> None:
        commands.register(ReviewProject, self.review)

    def review(self, command: ReviewProject) -> None:
        require_admin(self.actor, self.admin)
        key = command.project_id.value
        current = self.reviews.revision(key)
        if current is None:
            raise Conflict
        version, updated = current
        if command.updated != updated or (
                command.expected_version is not None and command.expected_version != version):
            raise Conflict
        self.reviews.mark(key, updated, command.reviewed)
