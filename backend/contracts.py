"""Public integration contract. This module has no application or domain dependencies."""
from dataclasses import dataclass
from enum import Enum
import json
import math
from typing import ClassVar
from uuid import UUID


class Topic(str, Enum):
    CREATED = 'projects.created'
    JOINED = 'projects.participant_joined'
    LEFT = 'projects.participant_left'
    PROPOSAL = 'projects.proposal_added'
    DELETED = 'projects.deleted'


class UnsupportedContractVersion(ValueError):
    pass


@dataclass(frozen=True)
class IntegrationEvent:
    schema_version: ClassVar[int] = 1
    topic: Topic
    event_id: UUID
    correlation_id: UUID
    causation_id: UUID
    occurred_at: float
    project_id: int
    project_version: int

    def __post_init__(self):
        if not isinstance(self.topic, Topic):
            raise ValueError('invalid topic')
        for value in (self.event_id, self.correlation_id, self.causation_id):
            if not isinstance(value, UUID):
                raise ValueError('invalid UUID')
        for value in (self.project_id, self.project_version):
            if type(value) is not int or not 0 < value < 2**63:
                raise ValueError('invalid project identifier or version')
        if type(self.occurred_at) not in (int, float) or not math.isfinite(self.occurred_at):
            raise ValueError('invalid timestamp')

    def to_json(self) -> str:
        # Explicit allowlist. Never serialize the source domain object.
        return json.dumps({
            'topic': self.topic.value, 'schema_version': self.schema_version,
            'event_id': str(self.event_id), 'correlation_id': str(self.correlation_id),
            'causation_id': str(self.causation_id), 'occurred_at': self.occurred_at,
            'project_id': self.project_id, 'project_version': self.project_version,
        }, separators=(',', ':'), allow_nan=False)

    @classmethod
    def from_json(cls, payload: str) -> 'IntegrationEvent':
        fields = json.loads(payload)
        version = fields.pop('schema_version')
        if type(version) is not int or version != cls.schema_version:
            raise UnsupportedContractVersion(version)
        fields['topic'] = Topic(fields['topic'])
        for key in ('event_id', 'correlation_id', 'causation_id'):
            fields[key] = UUID(fields[key])
        return cls(**fields)
