"""Notification consent and one-time linking, scoped to the current account."""
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from ..domain.exceptions import Forbidden
from .ports import CommandBus, CommandMessage


class Notifications(Protocol):
    def issue(self, user_id: UUID) -> dict: ...
    def revoke(self, user_id: UUID) -> None: ...


class NotificationSettings(Protocol):
    def status(self, actor: str) -> dict: ...


@dataclass(frozen=True)
class IssueNotificationLink(CommandMessage):
    pass


@dataclass(frozen=True)
class RevokeNotifications(CommandMessage):
    pass


@dataclass(frozen=True)
class NotificationStatus:
    """Read-only query."""


NotificationCommand = IssueNotificationLink | RevokeNotifications


def status(models: NotificationSettings, actor: str) -> dict:
    if not actor:
        raise Forbidden
    return models.status(actor)


@dataclass(frozen=True)
class NotificationHandlers:
    notifications: Notifications
    user_id: UUID

    def __post_init__(self):
        if not isinstance(self.user_id, UUID):
            raise Forbidden

    def register(self, commands: CommandBus) -> None:
        commands.register(IssueNotificationLink, self.issue)
        commands.register(RevokeNotifications, self.revoke)

    def issue(self, command: IssueNotificationLink) -> dict:
        return self.notifications.issue(self.user_id)

    def revoke(self, command: RevokeNotifications) -> None:
        self.notifications.revoke(self.user_id)
