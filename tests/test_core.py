"""Run without third-party packages, HTTP or persistent data."""
from contextlib import closing
import json
from pathlib import Path as FilePath
from uuid import UUID
import sqlite3
import tempfile
from unittest.mock import patch
from backend import bootstrap, settings
from backend.contracts import IntegrationEvent, Topic, UnsupportedContractVersion
from backend.application.integration import translate
from backend.application.ports import EventBus
from backend.domain.events import ProjectEvent
from backend.infrastructure.integrations import balances
from backend.infrastructure.persistence import sqlite_store as store
import unittest
from unittest.mock import create_autospec

from backend.bootstrap import parse_command
from backend.application import use_cases as commands
from backend.application.use_cases import account, Handlers
from backend.application.ports import CommandBus
from backend.application.projects import ProjectRepository
from backend.application.use_cases import UnitOfWork
from backend.application.moderation import Reviews
from backend.application.notifications import Notifications
from backend.application.use_cases import ReadModels
from backend.domain.entities import Project, Proposal, User
from backend.domain.events import (ParticipantJoined, ParticipantLeft, PhaseChanged, ProjectCreated,
                                   ProjectDeleted, ProposalAdded, SourceLinked, SourceUnlinked,
                                   TaskAttached, TaskDetached)
from backend.domain.exceptions import Conflict, Forbidden, Invalid, RateLimited, Unavailable
from backend.domain.value_objects import ProjectId, StellarAddress, ProjectDescription

ALICE = 'G' + 'A' * 55
BOB = 'G' + 'B' * 55
CAROL = 'G' + 'C' * 55


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.cards = create_autospec(ProjectRepository, instance=True, spec_set=True)
        self.alice = User(StellarAddress(ALICE))
        self.bob = User(StellarAddress(BOB))
        self.key = ProjectId(3)
        self.project = Project.create(self.key, self.alice, ProjectDescription('test'), 1)
        self.created = self.project.pending_events[0]
        self.project.acknowledge(1)
        self.cards.get.return_value = self.project
        self.cards.next_id.return_value = self.key
        self.cards.recent.return_value = 0
        self.cards.find.return_value = None

    def dispatch(self, payload, now):
        uow = create_autospec(UnitOfWork, instance=True)
        uow.projects = self.cards
        bus = Handlers(uow, create_autospec(Reviews, instance=True),
                       create_autospec(Notifications, instance=True), self.alice, ALICE, now).bus()
        return bus.dispatch(parse_command(payload))

    def test_membership_and_deletion(self):
        p = self.project
        self.assertIsInstance(self.created, ProjectCreated)
        p.join(self.bob, 2)
        self.assertIsInstance(p.pending_events[-1], ParticipantJoined)
        p.join(self.bob, 3)
        self.assertEqual(len(p.pending_events), 1)
        with self.assertRaises(Forbidden):
            p.delete(self.bob, 4)
        with self.assertRaises(Conflict):
            p.delete(self.alice, 5)
        p.leave(self.bob, 6)
        self.assertIsInstance(p.pending_events[-1], ParticipantLeft)
        p.leave(self.bob, 7)
        self.assertEqual(len(p.pending_events), 2)
        p.join(self.alice, 8)
        p.delete(self.alice, 9)
        self.assertEqual(p.pending_events[-1], ProjectDeleted(self.key, self.alice.address, 9))
        with self.assertRaises(Conflict):
            p.join(self.alice, 10)

    def test_proposal_identity_and_deletion(self):
        p = self.project
        p.add_proposal(Proposal(self.alice, ' x '), 2)
        self.assertEqual(p.pending_events[-1],
                         ProposalAdded(self.key, self.alice.address, 2, 'x'))
        p.add_proposal(Proposal(self.alice, 'x'), 3)
        self.assertEqual(len(p.pending_events), 1)
        p.add_proposal(Proposal(self.bob, 'x'), 4)
        self.assertIsInstance(p.pending_events[-1], ProposalAdded)
        with self.assertRaises(Conflict):
            p.delete(self.alice, 5)

    def test_submission_limit_and_optional_benefit(self):
        self.cards.recent.return_value = 4
        self.dispatch(dict(action='create', body=' hello '), 100)
        self.assertEqual(self.cards.save.call_args.args[0].pending_events[0],
            ProjectCreated(self.key, self.alice.address, 100, ProjectDescription('hello', '')))
        self.cards.recent.return_value = 5
        with self.assertRaises(RateLimited):
            self.dispatch(dict(action='note', id=3, body='text'), 101)
        self.cards.recent.assert_called_with(ALICE, 'note', 41)
        self.cards.save.assert_called_once()

    def test_duplicate_actions_do_not_bump_activity(self):
        for command in [dict(action='participate', id=3, join=True),
                        dict(action='note', id=3, body='text')]:
            self.dispatch(command, 100)
            self.project.acknowledge(1)
            self.cards.save.reset_mock()
            self.dispatch(command, 101)
            self.cards.save.assert_not_called()

    def test_address(self):
        for address in ('', 'A', 'G' + '0' * 55, None):
            with self.assertRaises(Invalid):
                StellarAddress(address)

    def test_stale_review(self):
        reviews = create_autospec(Reviews, instance=True)
        bus = Handlers(create_autospec(UnitOfWork, instance=True), reviews,
                       create_autospec(Notifications, instance=True), self.alice, ALICE, 100).bus()
        reviews.revision.return_value = (1, 10)
        with self.assertRaises(Conflict):
            bus.dispatch(parse_command(dict(id=1, updated=9, reviewed=True), private=True))
        reviews.mark.assert_not_called()
        bus.dispatch(parse_command(dict(id=1, updated=10, reviewed=True), private=True))
        reviews.mark.assert_called_once_with(1, 10, True)

    def test_validation(self):
        for command in [dict(action='create', body=' '), dict(action='delete', id=True),
                        dict(action='note', id=1, body='x'*1001),
                        dict(action='participate', id=1, join=1)]:
            with self.assertRaises(Invalid):
                self.dispatch(command, 100)
        self.cards.save.assert_not_called()

    def test_admin_access_is_checked_even_without_http(self):
        views = create_autospec(ReadModels, instance=True)
        with self.assertRaises(Forbidden):
            account(create_autospec(UnitOfWork, instance=True), create_autospec(Reviews, instance=True),
                    views, create_autospec(Notifications, instance=True),
                    actor=BOB, admin=ALICE, private=True, command=None, now=100)
        views.dashboard.assert_not_called()
        views.listing.assert_not_called()


class OutboxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        override = patch.object(settings, 'DB', folder.name + '/test.db')
        override.start()
        self.addCleanup(override.stop)
        store.init()
        self.writer = sqlite3.connect(settings.DB)
        self.addCleanup(self.writer.close)
        self.reader = sqlite3.connect(settings.DB)
        self.addCleanup(self.reader.close)
        self.bus = EventBus()
        self.uow = store.SQLiteUnitOfWork(self.writer, self.bus)
        self.key = ProjectId(1)
        self.actor = StellarAddress(ALICE)
        self.user = User(self.actor)
        self.project = Project.create(self.key, self.user, ProjectDescription('тест', 'польза'), 1)
        self.created = self.project.pending_events[0]
        self.seen = []

    def record(self, token, event):
        self.seen.append((token, event))

    def test_commit_rollback_and_duplicate_create(self):
        self.bus.subscribe('a', ProjectCreated, self.record)
        with self.uow as uow:
            uow.projects.save(self.project)
            self.assertFalse(store.deliver_one(self.reader, 'a', self.record))
        self.assertFalse(store.deliver_one(self.reader, 'a', self.record))
        self.assertEqual(self.project.pending_events, (self.created,))
        with self.uow as uow:
            uow.projects.save(self.project)
            uow.projects.save(self.project)
            uow.commit()
        self.assertFalse(self.project.pending_events)
        with self.uow as uow:
            bus = Handlers(uow, create_autospec(Reviews, instance=True),
                           create_autospec(Notifications, instance=True), self.user, ALICE, 2).bus()
            bus.dispatch(commands.CreateProject(ProjectDescription('тест')))
            uow.commit()
        self.assertTrue(store.deliver_one(self.reader, 'a', self.record))
        self.assertEqual(self.seen[0][1], self.created)
        self.assertFalse(store.deliver_one(self.reader, 'a', self.record))

    def test_failed_subscriber_restarts_with_same_id_and_keeps_order(self):
        def fail(token, event):
            self.record(token, event)
            raise RuntimeError()

        self.bus.subscribe('slow', ProjectEvent, fail)
        self.bus.subscribe('fast', ParticipantJoined, self.record)
        self.project.join(self.user, 2)
        joined = self.project.pending_events[-1]
        with self.uow as uow:
            uow.projects.save(self.project)
            uow.commit()
        with self.assertLogs('uvicorn.error', level='WARNING'):
            self.assertFalse(store.deliver_one(self.reader, 'slow', fail))
        self.assertFalse(store.deliver_one(self.reader, 'slow', self.record))
        self.assertTrue(store.deliver_one(self.reader, 'fast', self.record))
        self.assertEqual(self.seen[1][1], joined)
        self.assertFalse(store.deliver_one(self.reader, 'fast', self.record))
        store.init()
        with patch.object(store.time, 'time', return_value=10**11):
            self.assertTrue(store.deliver_one(self.writer, 'slow', self.record))
            self.assertEqual(self.seen[0], self.seen[2])
            self.assertEqual(self.seen[2][1].event_id, self.created.event_id)
            self.assertTrue(store.deliver_one(self.writer, 'slow', self.record))
            self.assertEqual(self.seen[3][1], joined)

    def test_round_trip_and_subscription_lifecycle(self):
        self.bus.subscribe('all', ProjectEvent, self.record)
        with self.assertRaises(ValueError):
            self.bus.subscribe('all', ParticipantLeft, self.record)
        workers = {}
        self.bus.start(workers.__setitem__)
        with self.assertRaises(RuntimeError):
            self.bus.subscribe('late', ProjectEvent, self.record)
        with self.uow as uow:
            p = self.project
            p.join(self.user, 2)
            uow.projects.save(p)
            p.leave(self.user, 3)
            p.delete(self.user, 4)
            uow.projects.save(p)
            other = Project.create(uow.projects.next_id(), self.user, ProjectDescription('два'), 5)
            other.add_proposal(Proposal(self.user, 'текст'), 6)
            uow.projects.save(other)
            events = list(p.pending_events + other.pending_events)
            self.assertEqual([e.kind for e in events], ['create','join','leave','delete','create','note'])
            uow.commit()
        with self.uow as uow:
            self.assertIsNone(uow.projects.get(p.id))
            loaded = uow.projects.get(other.id)
            self.assertEqual(loaded.proposals, other.proposals)
            self.assertFalse(loaded.pending_events)
        while store.deliver_one(self.reader, 'all', workers['all']):
            pass
        self.assertEqual([event for _, event in self.seen], events)
        self.assertEqual([e.event_id for _, e in self.seen], [e.event_id for e in events])
        self.assertEqual(len({e.event_id for e in events}), len(events))
        for (_, delivered), original in zip(self.seen, events):
            self.assertEqual(delivered.schema_version, 1)
            self.assertEqual(delivered.correlation_id, original.correlation_id)
            self.assertEqual(delivered.causation_id, original.causation_id)

    def test_event_uuid_shared_across_subscribers_only(self):
        other = ProjectCreated(self.key, self.actor, 1, self.created.description)
        self.assertIsInstance(self.created.event_id, UUID)
        self.assertEqual(self.created.event_id.version, 4)
        self.assertNotEqual(other.event_id, self.created.event_id)
        for name in ('a', 'b'):
            self.bus.subscribe(name, ProjectCreated, self.record)
        with self.uow as uow:
            uow.projects.save(self.project)
            uow.commit()
        for name in ('a', 'b'):
            self.assertTrue(store.deliver_one(self.reader, name, self.record))
        self.assertNotEqual(self.seen[0][0], self.seen[1][0])
        self.assertEqual([e.event_id for _, e in self.seen], [self.created.event_id] * 2)

    def test_legacy_payload_keeps_stable_identity(self):
        payload = json.dumps(dict(project_id=dict(value=1), actor=dict(value=ALICE), at=1))
        first = store.decode_event('join', payload)
        self.assertEqual(first.event_id.version, 5)
        self.assertEqual(first.correlation_id, first.event_id)
        self.assertIsNone(first.causation_id)
        self.assertEqual(first.event_id, store.decode_event('join', payload).event_id)
        self.assertNotEqual(first.event_id, store.decode_event('leave', payload).event_id)

    def test_outbox_failure_rolls_back_both_projects_and_preserves_uuids(self):
        self.bus.subscribe('a', ProjectEvent, self.record)
        self.writer.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON outbox
            WHEN (SELECT count(*) FROM outbox) = 1 BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError), self.uow as uow:
            uow.projects.save(self.project)
            other = Project.create(uow.projects.next_id(), self.user, ProjectDescription('два'), 2)
            uow.projects.save(other)
            uow.commit()
        for table in ('ideas', 'activity', 'events', 'outbox'):
            self.assertEqual(self.reader.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
        self.assertEqual(self.project.pending_events[0].event_id, self.created.event_id)
        self.assertEqual(len(other.pending_events), 1)

    def test_loaded_project_saves_only_new_changes(self):
        with self.uow as uow:
            uow.projects.save(self.project)
            uow.commit()
        with self.uow as uow:
            p = uow.projects.get(self.key)
            p.join(self.user, 2)
            uow.projects.save(p)
            p.add_proposal(Proposal(self.user, 'first'), 3)
            uow.projects.save(p)
            uow.commit()
        with self.uow as uow:
            p = uow.projects.get(self.key)
            p.leave(self.user, 4)
            p.add_proposal(Proposal(self.user, 'second'), 5)
            uow.projects.save(p)
            uow.commit()
        self.assertEqual(self.reader.execute('SELECT body,created FROM notes ORDER BY rowid').fetchall(),
                         [('first', 3), ('second', 5)])
        self.assertEqual(self.reader.execute('SELECT * FROM people').fetchall(), [])
        self.assertEqual(self.reader.execute('SELECT action FROM events ORDER BY rowid').fetchall(),
                         [('create',), ('join',), ('note',), ('leave',), ('note',)])

    def test_batch_rejoin_preserves_order_and_rejects_detached_changes(self):
        bob = User(StellarAddress(BOB))
        with self.uow as uow:
            self.project.join(self.user, 2)
            self.project.join(bob, 3)
            uow.projects.save(self.project)
            uow.commit()
        with self.uow as uow:
            p = uow.projects.get(self.key)
            p.leave(self.user, 4)
            p.join(self.user, 5)
            uow.projects.save(p)
            uow.commit()
        with self.uow as uow:
            self.assertEqual(uow.projects.get(self.key).participants, p.participants)
        p.leave(bob, 6)
        with self.assertRaises(Conflict), self.uow as uow:
            uow.projects.save(p)


    def enqueue(self, name='test', join=False):
        self.bus.subscribe(name, ProjectEvent, self.record)
        if join:
            self.project.join(self.user, 2)
        with self.uow as uow:
            uow.projects.save(self.project)
            uow.commit()

    def test_inbox_deduplicates_distinct_deliveries_after_restart(self):
        self.bus.subscribe('other', ProjectEvent, self.record)
        self.enqueue()
        with self.writer:
            self.writer.execute("""
                INSERT INTO outbox(subscriber,delivery_id,kind,payload)
                SELECT subscriber,'copy',kind,payload FROM outbox WHERE subscriber='test'""")
        self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        store.init()
        self.assertTrue(store.deliver_one(self.writer, 'test', self.record))
        self.assertTrue(store.deliver_one(self.writer, 'other', self.record))
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.reader.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
        self.assertEqual(self.reader.execute('SELECT subscriber,event_id FROM inbox ORDER BY subscriber')
                         .fetchall(), [('other', str(self.created.event_id)), ('test', str(self.created.event_id))])

    def test_retry_limit_unblocks_next_event_and_replay_preserves_ids(self):
        self.enqueue(join=True)
        def fail(token, event):
            self.record(token, event)
            raise RuntimeError('private details')

        with self.assertLogs('uvicorn.error', level='WARNING') as logs:
            for index, now in enumerate([100, 101, 103, 107, 115], 1):
                with patch.object(store.time, 'time', return_value=now):
                    self.assertEqual(store.deliver_one(self.reader, 'test', fail), index == 5)
                    if index < 5:
                        self.assertFalse(store.deliver_one(self.reader, 'test', fail))
        self.assertNotIn('private details', str(logs.output))
        self.assertEqual(len(self.seen), 5)
        token = self.seen[0][0]
        self.assertEqual(self.writer.execute(
            'SELECT delivery_id,attempts,error_type FROM dead_letters').fetchall(),
            [(token, 5, 'RuntimeError')])
        self.assertEqual(self.writer.execute('SELECT count(*) FROM inbox').fetchone()[0], 0)
        store.init()
        self.assertTrue(store.requeue(self.writer, token))
        self.assertFalse(store.requeue(self.writer, token))
        self.assertEqual(self.writer.execute('SELECT attempts,retry_at FROM outbox WHERE delivery_id=?',
                                             (token,)).fetchone(), (0, 0))
        self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        self.assertIsInstance(self.seen[-1][1], ParticipantJoined)
        self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        self.assertEqual(self.seen[-1][0], token)
        self.assertEqual(self.seen[-1][1].event_id, self.created.event_id)
        self.assertEqual(self.seen[-1][1].correlation_id, self.created.correlation_id)
        self.assertEqual(self.seen[-1][1].causation_id, self.created.causation_id)
        self.assertEqual(self.reader.execute('SELECT count(*) FROM dead_letters').fetchone()[0], 0)

    def test_storage_failure_does_not_ack_or_dead_letter(self):
        self.enqueue()
        self.writer.execute("""CREATE TRIGGER reject_ack BEFORE DELETE ON outbox
            BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.deliver_one(self.reader, 'test', self.record)
        self.assertEqual(self.writer.execute('SELECT attempts FROM outbox').fetchall(), [(0,)])
        self.assertEqual(self.writer.execute('SELECT count(*) FROM inbox').fetchone()[0], 0)
        with self.writer:
            self.writer.execute("UPDATE outbox SET payload='broken', attempts=4")
        with self.assertRaises(sqlite3.IntegrityError):
            store.deliver_one(self.reader, 'test', self.record)
        self.assertEqual(self.writer.execute('SELECT count(*) FROM dead_letters').fetchone()[0], 0)
        self.writer.execute('DROP TRIGGER reject_ack')
        with self.assertLogs('uvicorn.error', level='ERROR'):
            self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.writer.execute('SELECT error_type FROM dead_letters').fetchone(),
                         ('JSONDecodeError',))

    def test_failed_requeue_preserves_dead_letter(self):
        self.enqueue()
        with self.writer:
            self.writer.execute("UPDATE outbox SET kind='unknown', attempts=4")
        with self.assertLogs('uvicorn.error', level='ERROR'):
            store.deliver_one(self.reader, 'test', self.record)
        token = self.writer.execute('SELECT delivery_id FROM dead_letters').fetchone()[0]
        self.writer.execute("""CREATE TRIGGER reject_requeue BEFORE DELETE ON dead_letters
            BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.requeue(self.reader, token)
        self.assertEqual(self.writer.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
        self.assertEqual(self.writer.execute('SELECT delivery_id FROM dead_letters').fetchone(), (token,))


    def test_command_event_followup_chain_across_delivery_and_restart(self):
        self.bus.subscribe('chain', ProjectEvent, self.record)
        first = parse_command(dict(action='create', body='first', correlation_id='client',
                                   causation_id='client', command_id='client'))
        self.assertIsNone(first.causation_id)
        self.assertIsInstance(first.correlation_id, UUID)
        self.assertIsInstance(first.command_id, UUID)
        def execute(command):
            with self.uow as uow:
                Handlers(uow, create_autospec(Reviews, instance=True),
                         create_autospec(Notifications, instance=True), self.user, ALICE, 100
                         ).bus().dispatch(command)
                uow.commit()

        execute(first)
        store.init()
        following = []
        def follow(token, event):
            self.record(token, event)
            next_command = commands.JoinProject(event.project_id)
            following.append(next_command)
            execute(next_command)

        self.assertTrue(store.deliver_one(self.reader, 'chain', follow))
        self.assertTrue(store.deliver_one(self.reader, 'chain', self.record))
        created, joined = [event for _, event in self.seen]
        self.assertIsInstance(created, ProjectCreated)
        self.assertIsInstance(joined, ParticipantJoined)
        self.assertEqual(created.causation_id, first.command_id)
        self.assertEqual(following[0].causation_id, created.event_id)
        self.assertEqual(joined.causation_id, following[0].command_id)
        for message in (created, following[0], joined):
            self.assertEqual(message.correlation_id, first.correlation_id)
        independent = commands.JoinProject(self.key)
        self.assertIsNone(independent.causation_id)
        self.assertNotEqual(independent.correlation_id, first.correlation_id)

    def test_unknown_version_quarantined_without_rewriting_payload(self):
        self.enqueue()
        raw = self.reader.execute('SELECT payload FROM outbox').fetchone()[0]
        fields = json.loads(raw)
        self.assertEqual(fields['schema_version'], 1)
        for version in (True, '1', 1.0, None, 0, 2):
            payload = json.dumps(dict(fields, schema_version=version))
            with self.assertRaises(store.UnsupportedEventVersion):
                store.decode_event('create', payload)
        with self.writer:
            self.writer.execute('UPDATE outbox SET payload=?,attempts=4', (payload,))
        with self.assertLogs('uvicorn.error', level='ERROR'):
            self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        self.assertFalse(self.seen)
        token, saved, error = self.writer.execute(
            'SELECT delivery_id,payload,error_type FROM dead_letters').fetchone()
        self.assertEqual(error, 'UnsupportedEventVersion')
        self.assertEqual(saved, payload)
        self.assertTrue(store.requeue(self.writer, token))
        self.assertEqual(self.writer.execute('SELECT payload FROM outbox').fetchone()[0], payload)

    def test_old_uuid_payload_and_failure_scope(self):
        fields = json.loads(store.encode_event(self.created))
        for key in ('schema_version', 'correlation_id', 'causation_id'):
            del fields[key]
        old = store.decode_event('create', json.dumps(fields))
        self.assertEqual(old.event_id, self.created.event_id)
        self.assertEqual(old.correlation_id, old.event_id)
        self.assertIsNone(old.causation_id)
        self.enqueue()
        def fail(token, event):
            raise RuntimeError()
        with self.assertLogs('uvicorn.error', level='WARNING'):
            self.assertFalse(store.deliver_one(self.reader, 'test', fail))
        independent = commands.JoinProject(self.key)
        self.assertIsNone(independent.causation_id)
        self.assertNotEqual(independent.correlation_id, self.created.correlation_id)


    def test_revision_on_commit_noop_rollback_and_multiple_saves(self):
        with self.uow as uow:
            uow.projects.save(self.project)
            self.assertEqual(self.project.version, 0)
            uow.commit()
        self.assertEqual(self.project.version, 1)
        with self.uow as uow:
            project = uow.projects.get(self.key)
            project.join(self.user, 2)
            uow.projects.save(project)
            project.join(self.user, 3)
            uow.projects.save(project)
            project.leave(self.user, 4)
            uow.projects.save(project)
            uow.commit()
        self.assertEqual(project.version, 3)
        store.init()
        with self.uow as uow:
            project = uow.projects.get(self.key)
            self.assertEqual(project.version, 3)
            project.join(self.user, 5)
            uow.projects.save(project)
        self.assertEqual(project.version, 3)
        self.assertEqual(self.reader.execute('SELECT version FROM project_versions').fetchone(), (3,))

    def test_compare_and_swap_rejects_stale_repository_save(self):
        self.enqueue()
        for delete in (False, True):
            with self.assertRaises(Conflict), self.uow as uow:
                p = uow.projects.get(self.key)
                self.writer.execute('UPDATE project_versions SET version=version+1')
                if delete:
                    p.delete(self.user, 2)
                else:
                    p.join(self.user, 2)
                uow.projects.save(p)
                uow.commit()
        for table, count in [('ideas', 1), ('people', 0), ('outbox', 1), ('events', 1), ('retired', 0)]:
            self.assertEqual(self.reader.execute(f'SELECT count(*) FROM {table}').fetchone()[0], count)

    def test_concurrent_clients_and_admin_with_identical_timestamps(self):
        from backend import bootstrap
        with patch.object(settings, 'ADMIN', ALICE), patch.object(bootstrap.time, 'time', return_value=100):
            first = bootstrap.account(ALICE, False, dict(action='create', body='abc'))['ideas'][0]
            self.assertEqual(first['version'], 1)
            mark = dict(id=1, reviewed=True, updated=100, version=1)
            self.assertTrue(bootstrap.account(ALICE, True, mark)['ideas'][0]['reviewed'])
            join = dict(action='participate', id=1, join=True, version=1)
            current = bootstrap.account(BOB, False, join)['ideas'][0]
            self.assertEqual(current['version'], 2)
            self.assertEqual(first['updated'], current['updated'])
            self.assertFalse(bootstrap.account(ALICE, True, None)['ideas'][0]['reviewed'])
            with self.assertRaises(Conflict):
                bootstrap.account(ALICE, True, mark)
            for stale in (join, dict(action='note', id=1, body='stale', version=1),
                          dict(action='participate', id=1, join=False, version=1)):
                with self.assertRaises(Conflict):
                    bootstrap.account(BOB, False, stale)
            self.assertEqual(bootstrap.account(BOB, False, dict(join, version=2))['ideas'][0]['version'], 2)
            self.assertEqual(self.reader.execute('SELECT count(*) FROM events').fetchone(), (2,))
            self.assertEqual(dict(self.reader.execute(
                'SELECT subscriber,count(*) FROM outbox GROUP BY subscriber')),
                {'operations-log': 2, 'integration:operations-log': 2})
            bootstrap.account(BOB, False, dict(join, join=False, version=2))
            with self.assertRaises(Conflict):
                bootstrap.account(ALICE, False, dict(action='delete', id=1, version=1))
            self.assertFalse(bootstrap.account(ALICE, False, dict(action='delete', id=1, version=3))['ideas'])
            self.assertFalse(self.reader.execute('SELECT * FROM project_versions').fetchall())

    def test_reject_invalid_version(self):
        for value in (None, True, False, 0, -1, 1.0, '1', 2**63):
            with self.assertRaises(Invalid):
                parse_command(dict(action='note', id=1, body='test', version=value))


    def test_integration_contract_is_minimal_and_scoped(self):
        self.bus.subscribe('same', ProjectEvent, self.record)
        self.bus.integration.subscribe('same', None, self.record)
        self.bus.integration.subscribe('joined', Topic.JOINED, self.record)
        with self.assertRaises(ValueError):
            self.bus.subscribe('integration:same', ProjectEvent, self.record)
        with self.assertRaises(ValueError):
            self.bus.integration.subscribe('same', None, self.record)
        workers = {}
        self.bus.start(workers.__setitem__)
        with self.assertRaises(RuntimeError):
            self.bus.integration.subscribe('late', None, self.record)
        with self.uow as uow:
            uow.projects.save(self.project)
            self.project.join(self.user, 2)
            self.project.add_proposal(Proposal(self.user, 'secret note'), 3)
            uow.projects.save(self.project)
            originals = self.project.pending_events
            self.assertFalse(self.reader.execute('SELECT * FROM outbox').fetchall())
            uow.commit()
        rows = self.reader.execute("""SELECT payload FROM outbox
            WHERE subscriber='integration:same' ORDER BY seq""").fetchall()
        self.assertEqual(len(rows), 3)
        for (payload,), source, version in zip(rows, originals, (1, 2, 2)):
            fields = json.loads(payload)
            self.assertEqual(set(fields), {'schema_version', 'topic', 'event_id', 'causation_id',
                                          'correlation_id', 'occurred_at', 'project_id', 'project_version'})
            self.assertNotIn(ALICE, payload)
            self.assertNotIn('secret note', payload)
            message = IntegrationEvent.from_json(payload)
            self.assertEqual(message, translate(source, version))
            self.assertEqual(message.project_version, version)
            self.assertEqual(message.causation_id, source.event_id)
            self.assertEqual(message.correlation_id, source.correlation_id)
            self.assertNotEqual(message.event_id, source.event_id)
        for name, handler in workers.items():
            while store.deliver_one(self.reader, name, handler):
                pass
        external = [e for _, e in self.seen if isinstance(e, IntegrationEvent)]
        self.assertEqual([e.topic for e in external],
                         [Topic.CREATED, Topic.JOINED, Topic.PROPOSAL, Topic.JOINED])
        self.assertEqual(external[1].event_id, external[3].event_id)
        self.assertEqual(len(self.seen), 7)

    def test_integration_all_topics_and_strict_validation(self):
        for cls, topic in ((ParticipantLeft, Topic.LEFT), (ProjectDeleted, Topic.DELETED)):
            event = translate(cls(self.key, self.actor, 12), 3)
            self.assertEqual(event.topic, topic)
            self.assertEqual(IntegrationEvent.from_json(event.to_json()), event)
        fields = json.loads(event.to_json())
        for version in (True, 2, '1'):
            with self.assertRaises(UnsupportedContractVersion):
                IntegrationEvent.from_json(json.dumps(dict(fields, schema_version=version)))
        with self.assertRaises(TypeError):
            IntegrationEvent.from_json(json.dumps(dict(fields, actor=ALICE)))

    def test_integration_failure_rolls_back_both_queues(self):
        self.bus.integration.subscribe('sink', None, self.record)
        self.writer.execute("""CREATE TRIGGER reject_contract BEFORE INSERT ON outbox
            WHEN NEW.subscriber='integration:sink' BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.enqueue()
        for table in ('outbox', 'ideas', 'events', 'project_cards'):
            self.assertFalse(self.reader.execute(f'SELECT * FROM {table}').fetchall())

    def test_integration_replay_and_inbox(self):
        self.bus.integration.subscribe('sink', None, self.record)
        self.enqueue()
        name = 'integration:sink'
        with self.writer:
            self.writer.execute('UPDATE outbox SET attempts=4 WHERE subscriber=?', (name,))
        def fail(token, message):
            self.record(token, message)
            raise RuntimeError()
        with self.assertLogs('uvicorn.error', level='ERROR'):
            self.assertTrue(store.deliver_one(self.reader, name, fail))
        store.init()
        self.assertTrue(store.requeue(self.writer, self.seen[0][0]))
        with self.writer:
            self.writer.execute("""INSERT INTO outbox(subscriber,delivery_id,kind,payload)
                SELECT subscriber,'copy',kind,payload FROM outbox WHERE subscriber=?""", (name,))
        self.assertTrue(store.deliver_one(self.reader, name, self.record))
        self.assertTrue(store.deliver_one(self.reader, name, self.record))
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.seen[0], self.seen[1])


    def test_delivery_monitor_trace_and_privacy(self):
        from backend import bootstrap, observability
        self.bus.integration.subscribe('sink', None, self.record)
        self.enqueue()
        with patch.object(settings, 'ADMIN', ALICE):
            with self.assertRaises(Forbidden):
                bootstrap.monitor(BOB)
            with self.assertRaises(Invalid):
                bootstrap.monitor(ALICE, 'invalid')
            trace = bootstrap.monitor(ALICE, str(self.created.correlation_id))['trace']
        self.assertEqual(len(trace), 2)
        self.assertEqual(trace[1]['causation_id'], trace[0]['event_id'])
        self.assertEqual(trace[0]['state'], 'queued')
        self.assertTrue(store.deliver_one(self.reader, 'test', self.record))
        def fail(*args):
            raise RuntimeError('sensitive text')
        with self.assertLogs('uvicorn.error', level='WARNING'):
            self.assertFalse(store.deliver_one(self.reader, 'integration:sink', fail))
        report = observability.snapshot(self.reader)
        queues = {q['subscriber']: q for q in report['queues']}
        self.assertEqual(queues['test']['delivered'], 1)
        self.assertIsNotNone(queues['test']['avg_ms'])
        self.assertEqual(queues['integration:sink']['retrying'], 1)
        self.assertEqual(queues['integration:sink']['failures'], 1)
        for private in (ALICE, 'тест', 'польза', 'sensitive text', 'payload'):
            self.assertNotIn(private, json.dumps(report, ensure_ascii=False))
        with self.writer:
            self.writer.execute('UPDATE outbox SET attempts=4,retry_at=0')
        with self.assertLogs('uvicorn.error', level='ERROR'):
            self.assertTrue(store.deliver_one(self.reader, 'integration:sink', fail))
        dead = observability.snapshot(self.reader)['dead'][0]
        self.assertEqual(dead['error_type'], 'RuntimeError')
        self.assertTrue(store.requeue(self.writer, dead['delivery_id']))
        self.assertTrue(store.deliver_one(self.reader, 'integration:sink', self.record))
        chain = observability.snapshot(self.reader, str(self.created.correlation_id))
        self.assertFalse(chain['dead'])
        self.assertEqual([r['state'] for r in chain['trace']],
                         ['queued', 'queued', 'delivered', 'retry', 'dead', 'requeued', 'delivered'])
        self.assertFalse(observability.snapshot(self.reader, str(UUID(int=0)))['trace'])

    def test_trace_retention_protects_pending_and_rolls_back_with_delivery(self):
        from backend import observability
        self.enqueue()
        with self.writer:
            self.writer.execute('UPDATE delivery_trace SET at=0')
            observability.prune(self.writer, 31 * observability.DAY)
        self.assertEqual(self.reader.execute('SELECT count(*) FROM delivery_trace').fetchone()[0], 1)
        self.writer.execute("""CREATE TRIGGER reject_delivery BEFORE DELETE ON outbox
            BEGIN SELECT RAISE(ABORT, 'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.deliver_one(self.reader, 'test', self.record)
        self.assertEqual(self.reader.execute('SELECT state FROM delivery_trace').fetchall(), [('queued',)])
        self.writer.execute('DROP TRIGGER reject_delivery')
        store.deliver_one(self.reader, 'test', self.record)
        with self.writer:
            observability.prune(self.writer, 31 * observability.DAY)
        self.assertEqual(self.reader.execute('SELECT state FROM delivery_trace').fetchall(), [('delivered',)])


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        config = patch.multiple(settings, DB=str(root / 'test.db'), ADMIN=ALICE,
                                CONTACT_DIR=root, GRAPH=root / 'graph.json')
        config.start()
        self.addCleanup(config.stop)
        store.init()
        self.db = sqlite3.connect(settings.DB)
        self.addCleanup(self.db.close)
        self.read = store.SQLiteQueries()

    def create(self):
        from backend import bootstrap
        return bootstrap.account(ALICE, False, dict(action='create', body='abc'))['ideas'][0]

    def test_project_contributions_reviews_and_dynamic_identity(self):
        from backend import bootstrap
        card = self.create()
        self.assertTrue(card['canDelete'])
        bootstrap.account(BOB, False, dict(action='participate', id=1, join=True))
        item = bootstrap.account(BOB, False, dict(action='note', id=1, body='text'))['ideas'][0]
        self.assertTrue(item['joined'])
        self.assertEqual(item['notes'][0]['body'], 'text')
        self.assertFalse(self.read.listing(ALICE)['ideas'][0]['canDelete'])
        settings.GRAPH.write_text(json.dumps({'nodes': [{'id': BOB, 'n': 'Bob'}]}))
        public = bootstrap.public_list()
        self.assertEqual(public['ideas'][0]['people'], ['Bob'])
        self.assertNotIn('users', public)
        self.assertNotIn('reviewed', public['ideas'][0])
        self.assertNotIn(BOB, json.dumps(public))
        admin = bootstrap.account(ALICE, True, dict(id=1, reviewed=True, updated=item['updated'],
                                                    version=item['version']))
        self.assertTrue(admin['ideas'][0]['reviewed'])
        bob = next(u for u in admin['users'] if u['name'] == 'Bob')
        self.assertEqual((bob['ideas'], bob['notes'], bob['joined']), (0, 1, 1))
        bootstrap.account(BOB, False, dict(action='participate', id=1, join=False))
        self.assertFalse(self.read.dashboard()['ideas'][0]['reviewed'])
        self.assertEqual(self.db.execute('SELECT joined FROM admin_project_totals WHERE account=?',
                                         (BOB,)).fetchone(), (0,))

    def test_projection_failure_rolls_back_write_history_and_delivery(self):
        self.db.execute("""CREATE TRIGGER reject_read_model BEFORE INSERT ON project_contributions
            BEGIN SELECT RAISE(ABORT, 'projection failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.create()
        for table in ('ideas', 'project_cards', 'project_contributions', 'events', 'outbox', 'visits'):
            self.assertEqual(self.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_rebuild_is_repeatable_and_keeps_history_and_delivery(self):
        from backend import bootstrap
        self.create()
        bootstrap.account(BOB, False, dict(action='note', id=1, body='text'))
        before = self.read.dashboard()
        def snapshot():
            return [self.db.execute('SELECT * FROM ' + table).fetchall()
                    for table in ('events', 'outbox', 'visits', 'project_versions')]
        original = snapshot()
        with self.db:
            self.db.execute('DELETE FROM project_cards')
            self.db.execute('DELETE FROM project_contributions')
        self.assertFalse(bootstrap.public_list()['ideas'])
        for _ in range(2):
            store.rebuild_projections(self.db)
            self.assertEqual(self.read.dashboard(), before)
            self.assertEqual(snapshot(), original)
        self.db.execute("""CREATE TRIGGER broken_rebuild BEFORE INSERT ON project_cards
            BEGIN SELECT RAISE(ABORT, 'rebuild failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.rebuild_projections(self.db)
        self.assertEqual(self.read.dashboard(), before)

    def test_delete_removes_projections_but_not_action_history(self):
        from backend import bootstrap
        self.create()
        self.assertFalse(bootstrap.account(ALICE, False, dict(action='delete', id=1))['ideas'])
        self.assertFalse(self.db.execute('SELECT * FROM project_contributions').fetchall())
        user = self.read.dashboard()['users'][0]
        self.assertEqual(user['ideas'], 0)
        self.assertEqual([a['kind'] for a in user['actions']], ['delete', 'create'])

    def test_query_is_read_only_and_does_not_load_write_model(self):
        self.create()
        query = commands.QueryHandlers(self.read, BOB, ALICE)
        with self.assertRaises(Forbidden):
            query.execute(commands.AdminDashboard())
        with self.assertRaises(Forbidden):
            commands.QueryHandlers(self.read, '', ALICE).execute(commands.NotificationStatus())
        with self.assertRaises(sqlite3.OperationalError):
            self.read._read(lambda db: db.execute('DELETE FROM visits'))
        with patch.object(store.SQLiteProjectRepository, 'get', side_effect=AssertionError):
            self.assertEqual(query.execute(commands.ListProjects())['ideas'][0]['body'], 'abc')
        self.assertEqual(self.db.execute('SELECT account FROM visits').fetchall(), [(ALICE,)])


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.uow = create_autospec(UnitOfWork, instance=True)
        self.uow.__enter__.return_value = self.uow
        self.uow.projects = create_autospec(ProjectRepository, instance=True)
        self.uow.projects.recent.return_value = 0
        self.uow.projects.find.return_value = None
        self.uow.projects.next_id.return_value = ProjectId(1)
        self.reviews = create_autospec(Reviews, instance=True)
        self.notifications = create_autospec(Notifications, instance=True)
        self.views = create_autospec(ReadModels, instance=True)

    def run_command(self, command, private=False):
        return account(self.uow, self.reviews, self.views, self.notifications, actor=BOB,
                       admin=ALICE, private=private, command=command, now=123)

    def test_exactly_one_handler_and_errors_propagate(self):
        bus = CommandBus()
        called = []

        def handler(command):
            called.append(command)
            raise Conflict

        bus.register(commands.JoinProject, handler)
        with self.assertRaises(ValueError):
            bus.register(commands.JoinProject, handler)
        with self.assertRaises(LookupError):
            bus.dispatch(commands.LeaveProject(ProjectId(1)))
        join = parse_command(dict(action='participate', id=1, join=True))
        with self.assertRaises(Conflict):
            bus.dispatch(join)
        self.assertEqual(called, [commands.JoinProject(ProjectId(1))])

    def test_actor_and_time_are_server_owned(self):
        self.run_command(parse_command(dict(action='create', body='yes', actor=ALICE, now=0)))
        project = self.uow.projects.save.call_args.args[0]
        self.assertEqual(project.author.address.value, BOB)
        self.assertEqual(project.created_at, 123)
        self.uow.commit.assert_called_once()

    def test_review_cannot_bypass_authorization(self):
        command = commands.ReviewProject(ProjectId(1), 10, True)
        for private in (False, True):
            with self.assertRaises(Forbidden):
                self.run_command(command, private)
        with self.assertRaises(Forbidden):
            Handlers(self.uow, self.reviews, self.notifications, User(StellarAddress(BOB)),
                     ALICE, 100).bus().dispatch(command)
        self.reviews.mark.assert_not_called()
        self.uow.commit.assert_not_called()

    def test_notification_commands_and_status(self):
        uid = UUID(int=1)
        self.uow.identify.return_value.user_id = uid
        for op in ('link', 'revoke', 'status'):
            self.run_command(parse_command(dict(action='notify', op=op)))
        self.notifications.issue.assert_called_once_with(uid)
        self.notifications.revoke.assert_called_once_with(uid)
        self.assertEqual(self.views.status.call_count, 2)
        self.assertEqual(self.uow.identify.call_count, 3)

    def test_unknown_payloads_and_boolean_flags(self):
        for payload in ({}, {'action': []}, {'action': 'notify', 'op': 'other'},
                        {'action': 'participate', 'id': 1, 'join': 0}):
            with self.assertRaises(Invalid):
                parse_command(payload)
        with self.assertRaises(Invalid):
            parse_command(dict(id=1, reviewed=1, updated=2), private=True)


class ContextBoundaryTests(unittest.TestCase):
    def test_contexts_depend_only_on_shared_contracts_and_their_domain(self):
        import ast
        import inspect
        from backend.application import projects, moderation, notifications
        for module in (projects, moderation, notifications):
            allowed = {'dataclasses', 'typing', 'uuid', '.ports', '..domain.exceptions'}
            if module != notifications:
                allowed.add('..domain.value_objects')
            if module == projects:
                allowed.add('..domain.entities')
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, ast.ImportFrom):
                    self.assertIn('.' * node.level + (node.module or ''), allowed, module.__name__)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name, allowed, module.__name__)

    def test_moderation_uses_only_revision_and_review_port(self):
        from backend.application.moderation import ModerationHandlers, ReviewProject
        reviews = create_autospec(Reviews, instance=True, spec_set=True)
        reviews.revision.return_value = (2, 100)
        bus = CommandBus()
        ModerationHandlers(reviews, ALICE, ALICE).register(bus)
        with self.assertRaises(Conflict):
            bus.dispatch(ReviewProject(ProjectId(1), 100, True, expected_version=1))
        reviews.mark.assert_not_called()
        bus.dispatch(ReviewProject(ProjectId(1), 100, True, expected_version=2))
        reviews.mark.assert_called_once_with(1, 100, True)
        with self.assertRaises(LookupError):
            bus.dispatch(commands.DeleteProject(ProjectId(1)))

    def test_notification_commands_are_scoped_to_authenticated_actor(self):
        from backend.application.notifications import NotificationHandlers, IssueNotificationLink
        adapter = create_autospec(Notifications, instance=True, spec_set=True)
        with self.assertRaises(Forbidden):
            NotificationHandlers(adapter, '')
        bus = CommandBus()
        NotificationHandlers(adapter, UUID(int=1)).register(bus)
        bus.dispatch(IssueNotificationLink())
        adapter.issue.assert_called_once_with(UUID(int=1))
        with self.assertRaises(LookupError):
            bus.dispatch(commands.ReviewProject(ProjectId(1), 100, True))


class IntegrationSchemaTests(unittest.TestCase):
    def test_published_contract_matches_serializer(self):
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / 'contracts/project-event-v1.schema.json'
        schema = json.loads(path.read_text())
        source = ParticipantJoined(ProjectId(42), StellarAddress(ALICE), 123)
        payload = json.loads(translate(source, 3).to_json())
        self.assertEqual(set(schema['required']), set(payload))
        self.assertEqual(set(schema['properties']), set(payload))
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['properties']['topic']['enum']), {t.value for t in Topic})
        self.assertEqual(schema['properties']['schema_version']['const'], payload['schema_version'])


class LocalUserTests(unittest.TestCase):
    def setUp(self):
        from backend import bootstrap
        from backend.infrastructure.integrations import consent
        from backend.infrastructure.persistence.users import SQLiteDirectory
        self.app = bootstrap
        self.consent = consent
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = patch.multiple(settings, DB=folder.name + '/users.db', ADMIN=ALICE)
        config.start()
        self.addCleanup(config.stop)
        store.init()
        self.db = sqlite3.connect(settings.DB)
        self.addCleanup(self.db.close)
        self.directory = SQLiteDirectory(self.db)

    def test_gateway_identity_is_stable_and_private(self):
        first = self.app.account(BOB, False, None)['profile']
        user_id = UUID(first['userId'])
        self.assertEqual(user_id.version, 4)
        self.assertEqual(self.directory.resolve(user_id), StellarAddress(BOB))
        store.init()
        next_profile = self.app.account(BOB, False, dict(action='create', body='abc', userId='fake'))['profile']
        self.assertEqual(first['userId'], next_profile['userId'])
        self.assertEqual(first['registeredAt'], next_profile['registeredAt'])
        self.assertNotEqual(first['userId'], self.app.account(ALICE, False, None)['profile']['userId'])
        self.assertNotIn('profile', self.app.public_list())
        self.assertNotIn(str(user_id), json.dumps(self.app.public_list()))

    def test_existing_users_permissions_and_timestamps_migrate_once(self):
        with self.db:
            self.db.execute('INSERT INTO visits VALUES(?,?,?)', (ALICE, 12, 14))
            self.db.execute("INSERT INTO events VALUES(?,'create',1,5)", (BOB,))
            self.db.execute('INSERT INTO notify_permissions VALUES(?,?,?)', (BOB, 'legacy', 8))
        store.init()
        alice = self.directory.get(StellarAddress(ALICE))
        bob = self.directory.get(StellarAddress(BOB))
        self.assertEqual((alice.registered_at, alice.last_seen_at), (12, 14))
        self.assertEqual((bob.registered_at, bob.last_seen_at), (5, None))
        self.assertEqual(self.db.execute('SELECT * FROM subscriptions').fetchone(),
                         (str(bob.user_id), 'telegram', 8))
        store.init()
        self.assertEqual(self.directory.get(StellarAddress(BOB)), bob)
        self.assertTrue(self.consent.active(self.db, BOB))

    def test_start_requires_matching_account_and_token_is_single_use(self):
        def notify(op):
            return self.app.account(ALICE, False, dict(action='notify', op=op))
        def start(token, accounts):
            return self.consent.respond(self.db, dict(token=token, op='check', accounts=accounts))['status']
        old = notify('link')['token']
        key = notify('link')['token']
        self.assertEqual(start(old, [ALICE]), 'expired')
        self.assertEqual(start(key, []), 'different')
        self.assertEqual(start(key, [BOB]), 'different')
        self.assertFalse(notify('status')['allowed'])
        self.assertEqual(start(key, [BOB, ALICE]), 'yes')
        self.assertEqual(start(key, [ALICE]), 'expired')
        self.assertTrue(notify('status')['allowed'])
        self.assertIsNone(self.db.execute('SELECT nick FROM notify_permissions').fetchone()[0])
        self.assertFalse(notify('revoke')['allowed'])
        key = notify('link')['token']
        notify('revoke')
        self.assertEqual(start(key, [ALICE]), 'expired')

    def test_legacy_link_and_blocked_user(self):
        key = self.consent.issue(self.db, BOB)['token']
        with self.db:
            self.db.execute('UPDATE notify_links SET digest=?', (self.consent.digest(key),))
        msg = dict(op='check', token=key, accounts=[BOB])
        self.assertEqual(self.consent.respond(self.db, msg)['status'], 'ready')
        self.assertFalse(self.consent.active(self.db, BOB))
        self.assertEqual(self.consent.respond(self.db, dict(msg, op='no'))['status'], 'no')
        key = self.consent.issue(self.db, BOB)['token']
        with self.db:
            self.db.execute("UPDATE local_users SET status='blocked' WHERE account=?", (BOB,))
        with self.assertRaises(Forbidden):
            self.app.account(BOB, False, dict(action='create', body='no'))
        self.assertEqual(self.consent.respond(self.db, dict(msg, token=key))['status'], 'expired')
        self.assertFalse(self.consent.active(self.db, BOB))


class BannerTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        graph = Path(folder.name) / 'graph'
        graph.write_text(json.dumps({'nodes': [dict(id=BOB, n='Bob')]}))
        config = patch.multiple(settings, DB=folder.name+'/test.db', ADMIN=ALICE, GRAPH=graph)
        config.start()
        self.addCleanup(config.stop)
        store.init()

    def request(self, now, actor=ALICE, private=False, **payload):
        from backend import bootstrap
        with patch.object(bootstrap.time, 'time', return_value=now):
            result = bootstrap.account(actor, private, payload or None)
            return result.get('banners', result)

    def test_guest_rolling_day(self):
        from contextlib import closing
        store.record_guest(b'one', 5)
        store.record_guest(b'two', 6)
        store.record_guest(b'one', 10)
        with closing(sqlite3.connect(settings.DB)) as db:
            self.assertEqual(store.guests_last_day(db, 86405), 2)
            self.assertEqual(store.guests_last_day(db, 86406), 1)
            self.assertEqual(store.guests_last_day(db, 86410), 0)
            store.record_guest(b'three', 86411)
            self.assertEqual(db.execute('SELECT count(*) FROM guest_visits').fetchone()[0], 1)

    def test_digest_scope_and_visit(self):
        self.request(1, action='create', body='own')
        self.request(2, BOB, action='create', body='joined')
        self.request(3, BOB, action='create', body='other')
        self.request(4, action='participate', id=2, join=True)
        for i in [1, 2, 3]:
            self.request(10+i, BOB, action='note', id=i, body='note')
        self.request(15, BOB, action='participate', id=1, join=True)
        self.request(17, BOB, action='create', body='new')
        state = self.request(1804)
        self.assertEqual([x['kind'] for x in state['items']], ['news','name','telegram'])
        self.assertEqual([(x['action'], x['id']) for x in state['items'][0]['changes']],
                         [('create',4), ('join',1), ('note',2), ('note',1)])
        self.assertEqual(state, self.request(1805))
        self.request(1806, action='dismissBanner', visit=state['visit'], kind='news', permanent=True)
        self.request(1810, BOB, action='create', body='more')
        self.assertEqual([x['kind'] for x in self.request(3606)['items']], ['name','telegram'])

    def test_dismissal_expiry_and_stale_visit(self):
        first = self.request(1)
        self.assertEqual([x['kind'] for x in first['items']], ['name','telegram'])
        close = dict(action='dismissBanner', visit=first['visit'], kind='telegram', permanent=False)
        self.request(2, **close)
        self.assertFalse(self.request(1801, action='bannerActivity')['items'][-1]['kind']=='telegram')
        with self.assertRaises(Invalid):
            self.request(1802, **dict(close, permanent=True))
        self.assertNotEqual(first['visit'], self.request(3601)['visit'])
        with self.assertRaises(Conflict):
            self.request(3602, **close)
        self.assertEqual([i['kind'] for i in self.request(3603, BOB)['items']], ['telegram'])

    def test_admin_preview_is_personal_and_preserves_choice(self):
        visit = self.request(1)['visit']
        close = dict(action='dismissBanner', kind='name', permanent=True, visit=visit)
        self.request(2, **close)
        values = dict(news='show', name='show', telegram='hide')
        preview = dict(action='previewBanners', modes=values)
        with self.assertRaises(Forbidden):
            self.request(3, BOB, True, **preview)
        self.request(4, private=True, **preview)
        items = self.request(5)['items']
        self.assertEqual([x['kind'] for x in items], ['news','name'])
        self.assertTrue(all(x['test'] for x in items))
        self.assertIsNone(items[0]['changes'][0]['id'])
        with self.assertRaises(Conflict):
            self.request(6, **close)
        self.assertEqual(self.request(7, BOB)['items'], [dict(kind='telegram', test=False)])
        self.request(8, private=True, action='previewBanners', modes=dict.fromkeys(values, 'auto'))
        self.assertEqual(self.request(1808)['items'], [dict(kind='telegram', test=False)])


class PathTests(unittest.TestCase):
    """Problems, solutions, projects and programs with their tasks and balances."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        folder = FilePath(folder.name)
        for target, value in ((settings, dict(DATA=folder, DB=str(folder / 'list.db'), ADMIN=CAROL,
                                              BALANCES=folder / 'balances.json', GTM_SOCKET=None)),
                              (balances, dict(_last=None))):
            patcher = patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)
        store.init()
        self.now = 1000

    def act(self, actor, action, **fields):
        self.now += 10
        with patch.object(bootstrap.time, 'time', return_value=self.now):
            result = bootstrap.account(actor, False, dict(fields, action=action))
        return {card['id']: card for card in result['ideas']}

    def create(self, actor, body, **fields):
        return max(self.act(actor, 'create', body=body, **fields))

    def build(self):
        problem = self.create(ALICE, 'problem', phase='problem')
        solution = self.create(BOB, 'solution', source=problem)
        project = self.create(BOB, 'project', phase='project', source=solution)
        program = self.create(ALICE, 'program', phase='program', source=project)
        return problem, solution, project, program

    def test_path_grows_step_by_step(self):
        problem, solution, project, program = self.build()
        other = self.create(ALICE, 'other solution', source=problem)
        cards = self.act(ALICE, 'participate', id=other, join=True)
        self.assertEqual([cards[k]['phase'] for k in (problem, solution, project, program)],
                         ['problem', 'solution', 'project', 'program'])
        self.assertEqual(cards[problem]['chain'], [problem, solution, project, program, other])
        self.assertEqual(cards[project]['chain'], [problem, solution, project, program])
        self.assertEqual(cards[other]['chain'], [problem, other])
        self.assertEqual({k for k, card in cards.items() if card['waiting']}, {project, other})
        cards = self.act(ALICE, 'attach', id=project, task=7)
        self.assertFalse(cards[project]['waiting'])
        self.assertEqual(cards[project]['tasks'], [dict(id=7, canRemove=True)])

    def test_a_card_moves_to_the_next_step_in_place(self):
        problem = self.create(ALICE, 'problem', phase='problem')
        solution = self.create(BOB, 'solution', source=problem)
        self.act(ALICE, 'participate', id=solution, join=True)
        for actor in (ALICE, ''):
            with self.assertRaises(Forbidden):
                self.act(actor, 'phase', id=solution, phase='project')
        card = self.act(BOB, 'phase', id=solution, phase='project')[solution]
        self.assertEqual((card['phase'], len(card['people']), [s['id'] for s in card['sources']]),
                         ('project', 1, [problem]))
        self.assertEqual(self.act(CAROL, 'phase', id=solution, phase='solution')[solution]['phase'], 'solution')
        for key, phase in ((solution, 'problem'), (problem, 'solution')):
            with self.subTest(phase=phase), self.assertRaises(Conflict):
                self.act(CAROL, 'phase', id=key, phase=phase)
        for phase in ('idea', None, 2, ['project']):
            with self.subTest(phase=phase), self.assertRaises(Invalid):
                self.act(BOB, 'phase', id=solution, phase=phase)

    def test_links_follow_the_order_of_steps(self):
        problem = self.create(ALICE, 'problem', phase='problem')
        solution, same = self.create(BOB, 'solution'), self.create(BOB, 'same')
        for key, source in ((problem, solution), (solution, same), (solution, solution), (solution, 99)):
            with self.subTest(key=key, source=source), self.assertRaises(Conflict):
                self.act(ALICE, 'link', id=key, source=source)
        card = self.act(CAROL, 'link', id=solution, source=problem)[solution]
        self.assertEqual(card['sources'], [dict(id=problem, canRemove=True)])
        version = card['version']
        self.assertEqual(self.act(ALICE, 'link', id=solution, source=problem)[solution]['version'], version)
        with self.assertRaises(Conflict):
            self.act(ALICE, 'unlink', id=solution, source=problem, version=version - 1)
        self.assertEqual(self.act(ALICE, 'unlink', id=solution, source=problem)[solution]['sources'], [])

    def test_links_and_tasks_are_removed_by_those_responsible(self):
        mine, theirs = self.create(ALICE, 'problem', phase='problem'), self.create(ALICE, 'solution')
        self.act(ALICE, 'link', id=theirs, source=mine)
        self.act(CAROL, 'attach', id=theirs, task=5)
        card = self.act(BOB, 'participate', id=theirs, join=False)[theirs]
        self.assertFalse(card['canMove'] or card['sources'][0]['canRemove'] or card['tasks'][0]['canRemove'])
        for action, fields in (('unlink', dict(source=mine)), ('detach', dict(task=5))):
            with self.subTest(action=action), self.assertRaises(Forbidden):
                self.act(BOB, action, id=theirs, **fields)
            self.act(ALICE, action, id=theirs, **fields)

    def test_new_cards_with_links_are_atomic_and_repeatable(self):
        solution = self.create(BOB, 'solution')
        cards = self.act(ALICE, 'create', body='problem', phase='problem', target=solution)
        self.assertEqual(cards[solution]['chain'], [solution, 2])
        self.assertEqual(self.act(ALICE, 'create', body='problem', phase='problem', target=solution)[solution],
                         cards[solution])
        for fields in (dict(body='problem'), dict(body='problem', phase='program'),
                       dict(body='new', phase='program', target=solution),
                       dict(body='new', source=solution), dict(body='new', source=99)):
            with self.subTest(fields=fields), self.assertRaises(Conflict):
                self.act(ALICE, 'create', **fields)
        self.assertEqual(sorted(card['body'] for card in bootstrap.public_list()['ideas']), ['problem', 'solution'])

    def test_deletion_keeps_the_path_and_tasks(self):
        problem, solution, project, program = self.build()
        for actor, key in ((ALICE, problem), (BOB, solution), (BOB, project)):
            with self.subTest(key=key), self.assertRaises(Conflict):
                self.act(actor, 'delete', id=key)
        self.act(BOB, 'attach', id=program, task=5)
        with self.assertRaises(Conflict):
            self.act(ALICE, 'delete', id=program)
        self.assertTrue(self.act(ALICE, 'detach', id=program, task=5)[program]['canDelete'])
        cards = self.act(ALICE, 'delete', id=program)
        self.assertTrue(cards[project]['canDelete'] is False and program not in cards)
        with closing(sqlite3.connect(settings.DB)) as db:
            for table, count in (('links', 2), ('phases', 3), ('tasks', 0)):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], count)

    def test_changes_share_one_limit_and_reach_subscribers(self):
        key = self.create(ALICE, 'solution')
        with patch.object(self, 'now', 5000), patch.object(bootstrap.time, 'time', return_value=5000):
            for task in range(1, 21):
                bootstrap.account(ALICE, False, dict(action='attach', id=key, task=task))
            with self.assertRaises(RateLimited):
                bootstrap.account(ALICE, False, dict(action='attach', id=key, task=21))
        events = (PhaseChanged(ProjectId(1), StellarAddress(ALICE), 1, 'project'),
                  SourceLinked(ProjectId(1), StellarAddress(ALICE), 1, 2),
                  SourceUnlinked(ProjectId(1), StellarAddress(ALICE), 1, 2),
                  TaskAttached(ProjectId(1), StellarAddress(ALICE), 1, 3),
                  TaskDetached(ProjectId(1), StellarAddress(ALICE), 1, 3))
        for event in events:
            restored = store.decode_event(event.kind, store.encode_event(event))
            self.assertEqual((restored, restored.event_id), (event, event.event_id))

    def test_cards_left_by_a_release_without_steps(self):
        problem, solution, *_ = self.build()
        with closing(sqlite3.connect(settings.DB)) as db, db:
            db.execute('DELETE FROM phases')
            for table, column in (('ideas', 'id'), ('project_versions', 'idea'), ('activity', 'idea')):
                db.execute(f'DELETE FROM {table} WHERE {column}=?', (problem,))
        store.init()
        cards = {card['id']: card for card in bootstrap.public_list()['ideas']}
        self.assertEqual((cards[solution]['phase'], cards[solution]['sources']), ('solution', []))

    def test_balances_count_each_account_once(self):
        problem, solution, project, program = self.build()
        for actor, key in ((ALICE, problem), (ALICE, solution), (BOB, solution), (CAROL, solution)):
            self.act(actor, 'participate', id=key, join=True)
        totals = bootstrap.resources(BOB)
        self.assertEqual((totals['at'], totals['all']), (None, dict(people=3, labr=None, mtlrect=None)))
        settings.BALANCES.write_text(json.dumps(dict(
            at=900, holdings={ALICE: [10**7, 25 * 10**6], BOB: [2 * 10**7, 0]})))
        for step in ('fresh', 'file is gone'):
            with self.subTest(step=step):
                totals = bootstrap.resources(BOB)
                self.assertEqual(totals['at'], 900)
                self.assertEqual(totals['all'], dict(people=3, labr=3, mtlrect=2.5))
                self.assertEqual(totals['cards'][problem], dict(people=1, labr=1, mtlrect=2.5))
                self.assertEqual(totals['chains'][program], totals['all'])
                self.assertEqual(totals['phases']['project'], dict(people=0, labr=0, mtlrect=0))
            settings.BALANCES.unlink(missing_ok=True)

    def test_a_task_is_created_once_and_outside_the_transaction(self):
        key = self.create(ALICE, 'solution', benefit='benefit')
        def create(card, body, benefit, account):
            with closing(sqlite3.connect(settings.DB, timeout=0)) as db:
                db.execute('BEGIN IMMEDIATE')
            self.assertEqual((card, body, benefit, account), (key, 'solution', 'benefit', BOB))
            return 7
        with patch.object(bootstrap.gtm, 'create', side_effect=create) as created:
            with self.assertRaises(Conflict):
                bootstrap.create_task(BOB, dict(id=key, version=9))
            card = bootstrap.create_task(BOB, dict(id=key, version=1))['ideas'][0]
            self.assertEqual(card['tasks'], [dict(id=7, canRemove=True)])
            with self.assertRaises(Conflict):
                bootstrap.create_task(BOB, dict(id=key, version=card['version']))
            created.assert_called_once()
        with self.assertRaises(Unavailable):
            bootstrap.gtm.create(key, 'solution', '', BOB)

    def test_only_an_unknown_task_number_is_refused(self):
        key = self.create(ALICE, 'solution')
        for answer, error in (({'exists': False}, Invalid), ({'exists': True}, None), (Unavailable, None)):
            call = dict(side_effect=answer) if isinstance(answer, type) else dict(return_value=answer)
            with self.subTest(answer=answer), patch.object(bootstrap.gtm, '_call', **call):
                if error:
                    with self.assertRaises(error):
                        self.act(ALICE, 'attach', id=key, task=5)
                else:
                    self.act(ALICE, 'attach', id=key, task=5)
                    self.act(ALICE, 'detach', id=key, task=5)
        for task in (0, -1, 2**31, True, '5', None):
            with self.subTest(task=task), self.assertRaises(Invalid):
                self.act(ALICE, 'attach', id=key, task=task)
        self.act(ALICE, 'attach', id=key, task=5)
        with patch.object(bootstrap.gtm, '_call', return_value=dict(statuses={'5': 'done', '6': None})):
            self.assertEqual(bootstrap.tasks(BOB)['statuses'], {'5': 'done'})
