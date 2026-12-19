"""Run without third-party packages, HTTP or database fixtures."""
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
