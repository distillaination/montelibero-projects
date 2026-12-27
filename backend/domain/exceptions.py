
class Invalid(Exception):
    """Malformed command or field."""


class Forbidden(Exception):
    """The actor does not own this operation."""


class Conflict(Exception):
    """The current card state prevents this change."""


class RateLimited(Exception):
    """Too many submissions of the same kind."""


class Unavailable(Exception):
    """An external service needed for this change did not answer."""
