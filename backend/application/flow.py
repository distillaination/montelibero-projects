"""Read rules for the path from problems to programs. The aggregate owns the write rules."""
from dataclasses import dataclass, field

from ..domain.value_objects import Phase


@dataclass(frozen=True)
class Card:
    phase: str
    people: tuple[str, ...] = ()
    # Card id or task number, and the account that added it.
    sources: dict[int, str] = field(default_factory=dict)
    tasks: dict[int, str] = field(default_factory=dict)


class Path:
    def __init__(self, cards: dict[int, Card]):
        self.cards = cards
        self._later = {key: [] for key in cards}
        for key, card in cards.items():
            for source in card.sources:
                self._later[source].append(key)

    def later(self, key: int) -> list[int]:
        return self._later[key]

    def chain(self, key: int) -> set[int]:
        """The card, everything it grew out of and everything grown out of it."""
        def reach(near):
            found, queue = set(), [key]
            while queue:
                fresh = set(near(queue.pop())) - found
                found |= fresh
                queue.extend(fresh)
            return found
        return {key} | reach(lambda k: self.cards[k].sources) | reach(self.later)

    def waiting(self, key: int) -> bool:
        """A problem needs a solution, a solution a project, a project tasks, a program projects."""
        card = self.cards[key]
        if card.phase == 'project':
            return not card.tasks
        if card.phase == 'program':
            return not any(self.cards[k].phase == 'project' for k in card.sources)
        return not self._later[key]


def resources(path: Path, balances: tuple[float, dict] | None) -> dict:
    """Balances behind each card, phase and chain. Every account counts once in each total."""
    at, held = balances or (None, None)

    def total(keys):
        people = {account for key in keys for account in path.cards[key].people}
        result = dict(people=len(people), labr=None, mtlrect=None)
        if held is not None:
            for index, code in enumerate(('labr', 'mtlrect')):
                result[code] = sum(held[a][index] for a in people if a in held) / 10**7
        return result

    chains = {key: path.chain(key) for key in path.cards}
    return dict(at=at, all=total(path.cards), waiting=total(filter(path.waiting, path.cards)),
                phases={phase: total(k for k, card in path.cards.items() if card.phase == phase)
                        for phase in Phase.ORDER},
                cards={key: total([key]) for key in path.cards},
                chains={key: total(chain) for key, chain in chains.items() if len(chain) > 1})
