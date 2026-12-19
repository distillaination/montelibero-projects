"""Notification consent and one-time linking, scoped to the current account."""
from dataclasses import dataclass
from typing import Protocol

from ..domain.exceptions import Forbidden
from .ports import CommandBus, CommandMessage


class Notifications(Protocol):
    def issue(self, actor: str) -> dict: ...
    def revoke(self, actor: str) -> None: ...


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
    actor: str

    def __post_init__(self):
        if not self.actor:
            raise Forbidden

    def register(self, commands: CommandBus) -> None:
        commands.register(IssueNotificationLink, self.issue)
        commands.register(RevokeNotifications, self.revoke)

    def issue(self, command: IssueNotificationLink) -> dict:
        return self.notifications.issue(self.actor)

    def revoke(self, command: RevokeNotifications) -> None:
        self.notifications.revoke(self.actor)
