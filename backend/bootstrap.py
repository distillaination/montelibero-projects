"""Composition root. One SQLite connection per request."""
from contextlib import closing
import logging
import sqlite3
import time

from . import settings
from .application.ports import EventBus
from .domain.events import ProjectEvent
from .contracts import IntegrationEvent
from .domain.exceptions import Conflict, Forbidden, Invalid
from .domain.value_objects import Phase, ProjectDescription, ProjectId, TaskId
from .application import flow, use_cases as application
from .infrastructure.integrations import balances, consent, gtm
from .infrastructure.persistence import sqlite_store, banners


def log_event(delivery_id: str, event: ProjectEvent):
    logging.getLogger('uvicorn.error').info(
        'Project event %s schema_version=%s event_id=%s correlation_id=%s causation_id=%s delivery=%s',
        event.kind, event.schema_version, event.event_id, event.correlation_id,
        event.causation_id, delivery_id)


def log_integration(delivery_id: str, event: IntegrationEvent):
    logging.getLogger('uvicorn.error').info(
        'Integration %s schema_version=%s event_id=%s correlation_id=%s causation_id=%s delivery=%s',
        event.topic.value, event.schema_version, event.event_id, event.correlation_id,
        event.causation_id, delivery_id)


bus = EventBus()
bus.subscribe('operations-log', ProjectEvent, log_event)
bus.integration.subscribe('operations-log', None, log_integration)


def start() -> None:
    settings.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    sqlite_store.init()
    bus.start(sqlite_store.launch_worker)
    if settings.BOT_ENABLED:
        consent.start(settings.DB)


def monitor(actor: str, correlation_id: str | None = None) -> dict:
    application.moderation.require_admin(actor, settings.ADMIN)
    sqlite_store.SQLiteQueries().check_access(actor)
    try:
        return sqlite_store.SQLiteQueries().monitor(correlation_id)
    except ValueError as exc:
        raise Invalid from exc


def guest_visit(digest: bytes) -> None:
    try:
        sqlite_store.record_guest(digest, time.time())
    except sqlite3.Error:
        logging.getLogger('uvicorn.error').warning('Could not update guest count')


def public_list() -> dict:
    queries = application.QueryHandlers(sqlite_store.SQLiteQueries(), '', settings.ADMIN)
    return queries.execute(application.ListProjects())


def resources(actor: str) -> dict:
    queries = sqlite_store.SQLiteQueries()
    queries.check_access(actor)
    return flow.resources(queries.path(), balances.load())


def tasks(actor: str) -> dict:
    queries = sqlite_store.SQLiteQueries()
    queries.check_access(actor)
    numbers = {task for card in queries.path().cards.values() for task in card.tasks}
    return dict(canCreate=bool(settings.GTM_SOCKET), statuses=gtm.statuses(sorted(numbers)))


def create_task(actor: str, payload: dict) -> dict:
    """Create a task from the card and attach it. The remote call stays outside the transaction."""
    sqlite_store.SQLiteQueries().check_access(actor)
    key = ProjectId(payload.get('id')).value
    card = next((item for item in public_list()['ideas'] if item['id'] == key), None)
    if card is None or card['tasks'] or card['version'] != payload.get('version'):
        raise Conflict
    task = gtm.create(key, card['body'], card['benefit'] or '', actor)
    return account(actor, False, dict(action='attach', id=key, task=task))


def parse_command(payload: dict | None, private: bool = False) -> application.Command | application.NotificationStatus | None:
    """Translate the existing wire format. Identity and time never come from JSON."""
    if payload is None:
        return None
    version = payload.get('version')
    if 'version' in payload and version is None:
        raise Invalid
    if private:
        return application.ReviewProject(ProjectId(payload.get('id')), payload.get('updated'),
                                         payload.get('reviewed'), expected_version=version)
    match payload:
        case {'action': 'create'}:
            source, target = (key if key is None else ProjectId(key)
                              for key in (payload.get('source'), payload.get('target')))
            return application.CreateProject(
                ProjectDescription(payload.get('body'), payload.get('benefit', '')),
                phase=Phase(payload.get('phase', Phase().value)), source=source, target=target)
        case {'action': 'participate', 'join': True, 'id': key}:
            return application.JoinProject(ProjectId(key), expected_version=version)
        case {'action': 'participate', 'join': False, 'id': key}:
            return application.LeaveProject(ProjectId(key), expected_version=version)
        case {'action': 'note', 'id': key, 'body': body}:
            return application.AddProposal(ProjectId(key), body, expected_version=version)
        case {'action': 'phase', 'id': key, 'phase': phase}:
            return application.ChangePhase(ProjectId(key), Phase(phase), expected_version=version)
        case {'action': 'link', 'id': key, 'source': source}:
            return application.LinkSource(ProjectId(key), ProjectId(source), expected_version=version)
        case {'action': 'unlink', 'id': key, 'source': source}:
            return application.UnlinkSource(ProjectId(key), ProjectId(source), expected_version=version)
        case {'action': 'attach', 'id': key, 'task': task}:
            return application.AttachTask(ProjectId(key), TaskId(task), expected_version=version)
        case {'action': 'detach', 'id': key, 'task': task}:
            return application.DetachTask(ProjectId(key), TaskId(task), expected_version=version)
        case {'action': 'delete', 'id': key}:
            return application.DeleteProject(ProjectId(key), expected_version=version)
        case {'action': 'notify', 'op': 'link'}:
            return application.IssueNotificationLink()
        case {'action': 'notify', 'op': 'revoke'}:
            return application.RevokeNotifications()
        case {'action': 'notify', 'op': 'status'}:
            return application.NotificationStatus()
        case _:
            raise Invalid


def banner_request(actor, private, command):
    if private:
        application.moderation.require_admin(actor, settings.ADMIN)
    with closing(sqlite3.connect(settings.DB)) as db:
        with sqlite_store.SQLiteUnitOfWork(db, bus) as transaction:
            now = time.time()
            current = transaction.identify(actor, now)
            transaction.visit(actor, now)
            if private:
                banners.preview(db, actor, settings.ADMIN, command.get('modes'))
                result = dict(bannerModes=banners.modes(db, str(current.user_id)))
            elif command.get('action') == 'dismissBanner':
                banners.dismiss(db, actor, settings.ADMIN, command)
            elif command.get('action') != 'bannerActivity':
                raise Invalid
            transaction.commit()
    return result if private else sqlite_store.SQLiteQueries().banners(actor)


def account(actor: str, private: bool, command: dict | None) -> dict:
    if not actor or (private and actor != settings.ADMIN):
        raise Forbidden
    if command and ((private and command.get('action') == 'previewBanners') or
                    (not private and command.get('action') in ('dismissBanner', 'bannerActivity'))):
        return banner_request(actor, private, command)
    request = parse_command(command, private)
    if isinstance(request, application.AttachTask) and not gtm.exists(request.task.value):
        raise Invalid
    with closing(sqlite3.connect(settings.DB)) as db, db:
        result = application.account(
            sqlite_store.SQLiteUnitOfWork(db, bus), sqlite_store.SQLiteReviews(db),
            sqlite_store.SQLiteQueries(), sqlite_store.SQLiteNotifications(db),
            actor=actor, private=private, admin=settings.ADMIN, command=request, now=time.time(),
        )
        if private:
            result['bannerModes'] = banners.modes(db, banners.uid(db, actor))
            result['guests24h'] = sqlite_store.guests_last_day(db, time.time())
        elif 'profile' in result:
            result['banners'] = sqlite_store.SQLiteQueries().banners(actor)
        return result
