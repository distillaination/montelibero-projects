"""Card rules independent of storage, transport and time sources."""
from dataclasses import dataclass


class Invalid(Exception):
    """Malformed command or field."""


class Forbidden(Exception):
    """The actor does not own this operation."""


class Conflict(Exception):
    """The current card state prevents this change."""


class RateLimited(Exception):
    """Too many submissions of the same kind."""


@dataclass(frozen=True)
class Card:
    author: str
    has_notes: bool
    has_other_participants: bool

    def require_deletable(self, actor: str) -> None:
        if actor != self.author:
            raise Forbidden
        if self.has_notes or self.has_other_participants:
            raise Conflict

    def can_delete(self, actor: str) -> bool:
        try:
            self.require_deletable(actor)
        except (Forbidden, Conflict):
            return False
        return True


def card_id(value: object) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise Invalid
    return value


def text(value: object, limit: int, *, optional: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or '\0' in value:
        raise Invalid
    try:
        value.encode()
    except UnicodeError as exc:
        raise Invalid from exc
    if not optional and not value.strip():
        raise Invalid
    return value.strip()


def check_quota(recent: int) -> None:
    if recent >= 5:
        raise RateLimited
