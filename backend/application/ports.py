"""Interfaces used by the application. Each write runs in one transaction."""
from dataclasses import dataclass, field
import logging
from uuid import UUID, uuid4
from typing import Callable, Protocol, TypeVar
from ..domain.entities import Project
from ..domain.events import MessageTrace, ProjectEvent, message_scope
from ..domain.value_objects import ProjectId


class ProjectRepository(Protocol):
    def get(self, key: ProjectId) -> Project | None: ...
    def next_id(self) -> ProjectId: ...
    def recent(self, actor: str, kind: str, since: float) -> int: ...
    def save(self, project: Project) -> None: ...


class UnitOfWork(Protocol):
    projects: ProjectRepository

    def visit(self, actor: str, at: float) -> None: ...
    def __enter__(self) -> 'UnitOfWork': ...
    def __exit__(self, exc_type, exc, tb) -> None: ...
    def commit(self) -> None: ...


class Reviews(Protocol):
    def version(self, key: int) -> float | None: ...
    def mark(self, key: int, version: float, reviewed: bool) -> None: ...


class ReadModels(Protocol):
    def listing(self, actor: str) -> dict: ...
    def dashboard(self) -> dict: ...
    def status(self, actor: str) -> dict: ...


class Notifications(Protocol):
    def issue(self, actor: str) -> dict: ...
    def revoke(self, actor: str) -> None: ...


class EventHandler(Protocol):
    def __call__(self, delivery_id: str, event: ProjectEvent, /) -> None: ...


class EventBus:
    """Subscriptions are configured once, before serving requests."""

    def __init__(self):
        self._subscriptions = {}
        self._started = False

    def subscribe(self, name: str, event_type: type[ProjectEvent], handler: EventHandler):
        if self._started:
            raise RuntimeError('subscriptions already started')
        if not name or name in self._subscriptions:
            raise ValueError('subscriber needs a unique stable name')
        if not issubclass(event_type, ProjectEvent) or not callable(handler):
            raise TypeError('expected a project event type and a callable')
        self._subscriptions[name] = (event_type, handler)

    def recipients(self, event: ProjectEvent):
        return [name for name, (kind, _) in self._subscriptions.items()
                if isinstance(event, kind)]

    def start(self, launch):
        if self._started:
            return
        self._started = True
        for name, (_, handler) in self._subscriptions.items():
            launch(name, handler)


@dataclass(frozen=True, kw_only=True)
class CommandMessage(MessageTrace):
    command_id: UUID = field(default_factory=uuid4, compare=False)


C = TypeVar('C', bound=CommandMessage)


class CommandBus:
    """Synchronous dispatch to exactly one handler for the concrete command type."""

    def __init__(self):
        self._handlers = {}

    def register(self, command_type: type[C], handler: Callable[[C], dict | None]) -> None:
        if command_type in self._handlers:
            raise ValueError(f'duplicate handler for {command_type.__name__}')
        self._handlers[command_type] = handler

    def dispatch(self, command: CommandMessage) -> dict | None:
        handler = self._handlers.get(type(command))
        if handler is None:
            raise LookupError(f'unregistered command {type(command).__name__}')
        logging.getLogger('uvicorn.error').info(
            'Dispatch %s command_id=%s correlation_id=%s causation_id=%s',
            type(command).__name__, command.command_id, command.correlation_id, command.causation_id)
        with message_scope(command.correlation_id, command.command_id):
            return handler(command)
