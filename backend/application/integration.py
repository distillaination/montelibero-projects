"""Translate private domain changes into versioned, minimal project notifications."""
from typing import Callable
from uuid import NAMESPACE_URL, uuid5

from ..contracts import IntegrationEvent, Topic
from ..domain.events import (ParticipantJoined, ParticipantLeft, ProjectCreated,
                             ProjectDeleted, ProjectEvent, ProposalAdded)

TOPICS = {
    ProjectCreated: Topic.CREATED,
    ParticipantJoined: Topic.JOINED,
    ParticipantLeft: Topic.LEFT,
    ProposalAdded: Topic.PROPOSAL,
    ProjectDeleted: Topic.DELETED,
}
PREFIX = 'integration:'
IntegrationHandler = Callable[[str, IntegrationEvent], None]


def translate(event: ProjectEvent, version: int) -> IntegrationEvent:
    topic = TOPICS[type(event)]
    message_id = uuid5(NAMESPACE_URL, f'montelibero-projects:{topic.value}:{event.event_id}')
    return IntegrationEvent(topic, message_id, event.correlation_id, event.event_id,
                            event.at, event.project_id.value, version)


class IntegrationBus:
    def __init__(self):
        self._subscriptions = {}
        self._started = False

    def subscribe(self, name: str, topic: Topic | None, handler: IntegrationHandler):
        """Use None for all topics. Names are isolated from domain subscriptions."""
        if self._started:
            raise RuntimeError('subscriptions already started')
        if not name or name in self._subscriptions:
            raise ValueError('subscriber needs a unique stable name')
        if (topic is not None and not isinstance(topic, Topic)) or not callable(handler):
            raise TypeError('expected a topic and a callable')
        self._subscriptions[name] = (topic, handler)

    def deliveries(self, event: ProjectEvent, version: int):
        topic = TOPICS.get(type(event))
        if topic is None:
            return
        names = [name for name, (selected, _) in self._subscriptions.items()
                 if selected is None or selected == topic]
        if names:
            payload = translate(event, version).to_json()
            for name in names:
                yield PREFIX + name, topic.value, payload

    def start(self, launch):
        if self._started:
            return
        self._started = True
        for name, (topic, handler) in self._subscriptions.items():
            def checked(token, message, selected=topic, callback=handler):
                if not isinstance(message, IntegrationEvent) or (
                        selected is not None and message.topic != selected):
                    raise ValueError('unexpected integration event')
                callback(token, message)
            launch(PREFIX + name, checked)
