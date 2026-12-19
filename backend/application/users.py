"""Local identities. Only the trusted Stellar gateway authenticates requests."""
from dataclasses import dataclass
from enum import Enum
from typing import Protocol
from uuid import UUID

from ..domain.exceptions import Forbidden
from ..domain.value_objects import StellarAddress


class Status(str, Enum):
    ACTIVE = 'active'
    BLOCKED = 'blocked'


@dataclass(frozen=True)
class LocalUser:
    user_id: UUID
    address: StellarAddress
    status: Status
    registered_at: float
    last_seen_at: float | None

    def require_active(self):
        if self.status != Status.ACTIVE:
            raise Forbidden


class Directory(Protocol):
    def get(self, address: StellarAddress) -> LocalUser | None: ...
    def register(self, address: StellarAddress, now: float) -> LocalUser: ...
    def resolve(self, user_id: UUID) -> StellarAddress | None: ...


def identify(directory: Directory, actor: str, now: float) -> LocalUser:
    if not actor:
        raise Forbidden
    address = StellarAddress(actor)
    user = directory.get(address) or directory.register(address, now)
    user.require_active()
    return user
