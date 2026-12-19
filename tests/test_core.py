"""Run without third-party packages, HTTP or database fixtures."""
import unittest
from unittest.mock import create_autospec

from backend.application import account, change, review
from backend.domain import Card, Conflict, Forbidden, Invalid, RateLimited
from backend.ports import Cards, Notifications, Views


class CardTests(unittest.TestCase):
    def setUp(self):
        self.cards = create_autospec(Cards, instance=True, spec_set=True)
        self.cards.card.return_value = Card('alice', False, False)
        self.cards.recent.return_value = 0

    def test_delete_rule_is_identical_for_display_and_execution(self):
        for actor, notes, others, error in [
            ('alice', False, False, None),
            ('alice', True, False, Conflict),
            ('alice', False, True, Conflict),
            ('bob', False, False, Forbidden),
        ]:
            with self.subTest(actor=actor, notes=notes, others=others):
                self.cards.reset_mock()
                card = Card('alice', notes, others)
                self.cards.card.return_value = card
                self.assertEqual(card.can_delete(actor), error is None)
                command = dict(action='delete', id=3)
                if error:
                    with self.assertRaises(error):
                        change(self.cards, actor, command, 100)
                    self.cards.delete.assert_not_called()
                    self.cards.record.assert_not_called()
                else:
                    change(self.cards, actor, command, 100)
                    self.cards.delete.assert_called_once_with(3)
                    self.cards.record.assert_called_once_with(actor, 'delete', 3, 100)

    def test_submission_limit_and_optional_benefit(self):
        self.cards.recent.return_value = 4
        self.cards.create.return_value = 9
        change(self.cards, 'alice', dict(action='create', body=' hello '), 100)
        self.cards.create.assert_called_once_with('alice', 'hello', '', 100)
        self.cards.recent.return_value = 5
        with self.assertRaises(RateLimited):
            change(self.cards, 'alice', dict(action='note', id=9, body='text'), 101)
        self.cards.recent.assert_called_with('alice', 'note', 41)
        self.cards.note.assert_not_called()

    def test_duplicate_actions_do_not_bump_activity(self):
        self.cards.participate.return_value = self.cards.note.return_value = False
        self.cards.create.return_value = None
        for command in [dict(action='participate', id=2, join=True),
                        dict(action='note', id=2, body='text'), dict(action='create', body='text')]:
            change(self.cards, 'alice', command, 100)
        self.cards.record.assert_not_called()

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
                change(self.cards, 'alice', command, 100)
        self.cards.record.assert_not_called()

    def test_admin_access_is_checked_even_without_http(self):
        views = create_autospec(Views, instance=True)
        with self.assertRaises(Forbidden):
            account(self.cards, views, create_autospec(Notifications, instance=True),
                    actor='bob', admin='alice', private=True, command=None, now=100)
        views.dashboard.assert_not_called()
        views.visit.assert_not_called()
