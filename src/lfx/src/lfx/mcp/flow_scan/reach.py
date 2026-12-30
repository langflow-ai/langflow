"""Which labelled components reach each component, keeping at most a fixed number per kind.

A component keeps at most ``REACH_CAP`` labels of each kind, and each pair of
component and label is handled once, so the work grows with the number of
connections times the cap, never with the square of the flow's size. Whether a
kind reaches a component is never lost; which components reach it is, past the cap,
so a check that needs all of them treats a full set as holding any component.
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sized

REACH_CAP = 32

State = tuple[str, str]
Labels = dict[str, dict[str, None]]


def spread(seeds: Iterable[tuple[State, str, str]], forward: Callable[[State], list[State]]) -> dict[State, Labels]:
    """Carry each seed's ``(kind, label)`` from its state along ``forward``; a state holds ``REACH_CAP`` per kind."""
    found: dict[State, Labels] = {}
    steps: dict[State, list[State]] = {}
    queue = deque(seeds)
    while queue:
        state, kind, label = queue.popleft()
        if state not in steps:
            steps[state] = forward(state)
        for nxt in steps[state]:
            labels = found.setdefault(nxt, {}).setdefault(kind, {})
            if label in labels or len(labels) >= REACH_CAP:
                continue
            labels[label] = None
            queue.append((nxt, kind, label))
    return found


def labels_at(found: dict[State, Labels], states: Iterable[State], kinds: Iterable[str]) -> list[str]:
    """The labels of these kinds that reached any of these states, without repeats."""
    seen: dict[str, None] = {}
    for state in states:
        held = found.get(state, {})
        for kind in kinds:
            seen.update(held.get(kind, {}))
    return list(seen)


def full(nodes: Sized) -> bool:
    """The set reached the cap: components past it were not kept, so it may hold any kind of component."""
    return len(nodes) >= REACH_CAP
