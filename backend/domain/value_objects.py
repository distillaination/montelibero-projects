"""Validated values. Authentication and signature verification belong to the gateway."""
import re
from dataclasses import dataclass
from typing import ClassVar

from .exceptions import Invalid


@dataclass(frozen=True)
class ProjectId:
    value: int

    def __post_init__(self):
        if type(self.value) is not int or not 0 < self.value < 2**63:
            raise Invalid


@dataclass(frozen=True)
class TaskId:
    """Number of a task in the external task manager."""
    value: int

    def __post_init__(self):
        if type(self.value) is not int or not 0 < self.value < 2**31:
            raise Invalid


@dataclass(frozen=True)
class Phase:
    """A step on the way from a problem to a program. Later steps grow out of earlier ones."""
    ORDER: ClassVar[tuple[str, ...]] = ('problem', 'solution', 'project', 'program')
    value: str = 'solution'

    def __post_init__(self):
        if self.value not in self.ORDER:
            raise Invalid

    def precedes(self, other: 'Phase') -> bool:
        return self.ORDER.index(self.value) < self.ORDER.index(other.value)


@dataclass(frozen=True)
class StellarAddress:
    value: str

    def __post_init__(self):
        if not isinstance(self.value, str) or not re.fullmatch('G[A-Z2-7]{55}', self.value):
            raise Invalid


@dataclass(frozen=True)
class ProjectDescription:
    body: str
    benefit: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'body', text(self.body, 2000))
        object.__setattr__(self, 'benefit', text(self.benefit, 1000, optional=True))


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
