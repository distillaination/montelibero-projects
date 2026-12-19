"""Run without third-party packages, HTTP or persistent data."""
import json
from uuid import UUID
import sqlite3
import tempfile
from unittest.mock import patch
from backend import settings
from backend.application.ports import EventBus
from backend.domain.events import ProjectEvent
from backend.infrastructure.persistence import sqlite_store as store
import unittest
from unittest.mock import create_autospec

from backend.application.use_cases import account, change, review
from backend.application.ports import Cards, Notifications, Views
from backend.domain.entities import Project, Proposal, User
from backend.domain.events import (ParticipantJoined, ParticipantLeft, ProjectCreated,
                                   ProjectDeleted, ProposalAdded)
from backend.domain.exceptions import Conflict, Forbidden, Invalid, RateLimited
from backend.domain.value_objects import ProjectId, StellarAddress, ProjectDescription

ALICE = 'G' + 'A' * 55
BOB = 'G' + 'B' * 55


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.cards = create_autospec(Cards, instance=True, spec_set=True)
        self.alice = User(StellarAddress(ALICE))
        self.bob = User(StellarAddress(BOB))
        self.key = ProjectId(3)
        self.project, self.created = Project.create(self.key, self.alice, ProjectDescription('test'), 1)
        self.cards.load.return_value = self.project
        self.cards.next_id.return_value = self.key
        self.cards.recent.return_value = 0

    def test_membership_and_deletion(self):
        p = self.project
        self.assertIsInstance(self.created, ProjectCreated)
        self.assertIsInstance(p.join(self.bob, 2), ParticipantJoined)
        self.assertIsNone(p.join(self.bob, 3))
        with self.assertRaises(Forbidden):
            p.delete(self.bob, 4)
        with self.assertRaises(Conflict):
            p.delete(self.alice, 5)
        self.assertIsInstance(p.leave(self.bob, 6), ParticipantLeft)
        self.assertIsNone(p.leave(self.bob, 7))
        p.join(self.alice, 8)
        self.assertEqual(p.delete(self.alice, 9), ProjectDeleted(self.key, self.alice.address, 9))
        with self.assertRaises(Conflict):
            p.join(self.alice, 10)

    def test_proposal_identity_and_deletion(self):
        p = self.project
        self.assertEqual(p.add_proposal(Proposal(self.alice, ' x '), 2),
                         ProposalAdded(self.key, self.alice.address, 2, 'x'))
        self.assertIsNone(p.add_proposal(Proposal(self.alice, 'x'), 3))
        self.assertIsInstance(p.add_proposal(Proposal(self.bob, 'x'), 4), ProposalAdded)
        with self.assertRaises(Conflict):
            p.delete(self.alice, 5)

    def test_submission_limit_and_optional_benefit(self):
        self.cards.recent.return_value = 4
        change(self.cards, ALICE, dict(action='create', body=' hello '), 100)
        self.cards.save.assert_called_once_with(
            ProjectCreated(self.key, self.alice.address, 100, ProjectDescription('hello', '')))
        self.cards.recent.return_value = 5
        with self.assertRaises(RateLimited):
            change(self.cards, ALICE, dict(action='note', id=3, body='text'), 101)
        self.cards.recent.assert_called_with(ALICE, 'note', 41)
        self.cards.save.assert_called_once()

    def test_duplicate_actions_do_not_bump_activity(self):
        for command in [dict(action='participate', id=3, join=True),
                        dict(action='note', id=3, body='text')]:
            change(self.cards, ALICE, command, 100)
            self.cards.save.reset_mock()
            change(self.cards, ALICE, command, 101)
            self.cards.save.assert_not_called()

    def test_address(self):
        for address in ('', 'A', 'G' + '0' * 55, None):
            with self.assertRaises(Invalid):
                StellarAddress(address)

    def test_stale_review(self):
        self.cards.version.return_value = 10
        with self.assertRaises(Conflict):
            review(self.cards, dict(id=1, updated=9, reviewed=True))
        self.cards.mark.assert_not_called()
        review(self.cards, dict(id=1, updated=10, reviewed=True))
        self.cards.mark.assert_called_once_with(1, 10, True)

    def test_validation(self):
        for command in [dict(action='create', body=' '), dict(action='delete', id=True),
                        dict(action='note', id=1, body='x'*1001),
                        dict(action='participate', id=1, join=1)]:
            with self.assertRaises(Invalid):
                change(self.cards, ALICE, command, 100)
        self.cards.save.assert_not_called()

    def test_admin_access_is_checked_even_without_http(self):
        views = create_autospec(Views, instance=True)
        with self.assertRaises(Forbidden):
            account(self.cards, views, create_autospec(Notifications, instance=True),
                    actor=BOB, admin=ALICE, private=True, command=None, now=100)
        views.dashboard.assert_not_called()
        views.visit.assert_not_called()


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
        self.cards = store.SQLiteCards(self.writer, self.bus)
        self.key = ProjectId(1)
        self.actor = StellarAddress(ALICE)
        self.created = ProjectCreated(self.key, self.actor, 1, ProjectDescription('тест', 'польза'))
        self.seen = []

    def record(self, token, event):
        self.seen.append((token, event))

    def test_commit_rollback_and_duplicate_create(self):
        self.bus.subscribe('a', ProjectCreated, self.record)
        self.cards.save(self.created)
        self.assertFalse(store.deliver_one(self.reader, 'a', self.record))
        self.writer.rollback()
        self.assertFalse(store.deliver_one(self.reader, 'a', self.record))
        with self.writer:
            self.cards.save(self.created)
            self.cards.save(self.created)
        self.assertTrue(store.deliver_one(self.reader, 'a', self.record))
        self.assertEqual(self.seen[0][1], self.created)
        self.assertFalse(store.deliver_one(self.reader, 'a', self.record))

    def test_failed_subscriber_restarts_with_same_id_and_keeps_order(self):
        def fail(token, event):
            self.record(token, event)
            raise RuntimeError()

        self.bus.subscribe('slow', ProjectEvent, fail)
        self.bus.subscribe('fast', ParticipantJoined, self.record)
        joined = ParticipantJoined(self.key, self.actor, 2)
        with self.writer:
            self.cards.save(self.created)
            self.cards.save(joined)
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
        events = [self.created, ParticipantJoined(self.key, self.actor, 2),
                  ParticipantLeft(self.key, self.actor, 3),
                  ProjectDeleted(self.key, self.actor, 4),
                  ProjectCreated(ProjectId(2), self.actor, 5, ProjectDescription('два')),
                  ProposalAdded(ProjectId(2), self.actor, 6, 'текст')]
        with self.writer:
            for event in events:
                self.cards.save(event)
        while store.deliver_one(self.reader, 'all', workers['all']):
            pass
        self.assertEqual([event for _, event in self.seen], events)
        self.assertEqual([e.event_id for _, e in self.seen], [e.event_id for e in events])
        self.assertEqual(len({e.event_id for e in events}), len(events))

    def test_event_uuid_shared_across_subscribers_only(self):
        other = ProjectCreated(self.key, self.actor, 1, self.created.description)
        self.assertIsInstance(self.created.event_id, UUID)
        self.assertEqual(self.created.event_id.version, 4)
        self.assertNotEqual(other.event_id, self.created.event_id)
        for name in ('a', 'b'):
            self.bus.subscribe(name, ProjectCreated, self.record)
        with self.writer:
            self.cards.save(self.created)
        for name in ('a', 'b'):
            self.assertTrue(store.deliver_one(self.reader, name, self.record))
        self.assertNotEqual(self.seen[0][0], self.seen[1][0])
        self.assertEqual([e.event_id for _, e in self.seen], [self.created.event_id] * 2)

    def test_legacy_payload_keeps_stable_identity(self):
        payload = json.dumps(dict(project_id=dict(value=1), actor=dict(value=ALICE), at=1))
        first = store.decode_event('join', payload)
        self.assertEqual(first.event_id.version, 5)
        self.assertEqual(first.event_id, store.decode_event('join', payload).event_id)
        self.assertNotEqual(first.event_id, store.decode_event('leave', payload).event_id)
