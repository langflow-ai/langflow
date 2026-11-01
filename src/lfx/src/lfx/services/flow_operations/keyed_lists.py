"""Keyed lists, indexed by item key.

Outputs, tool actions and table rows are lists whose items carry a key: an
output's ``name``, a tool action's first tag, a row's ``__id__``. A write finds
its item through an index instead of scanning the list, and building the index
checks that every item has a unique key. A write through a selector also
requires finite positions. The last item takes the slot of a removed item.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.services.flow_operations.exceptions import FlowOperationValidationError

if TYPE_CHECKING:
    from lfx.services.flow_operations.schema import KeyedList


def _quoted(value: str) -> str:
    return repr(value)


class ListIndex:
    """The items of one keyed list by key and their slots in the array."""

    __slots__ = ("by_key", "items", "keyed", "positions_checked", "slots")

    __slots__ = ("items", "keyed", "keyless", "repeated", "slots", "unpositioned")

    def __init__(self, keyed: KeyedList, items: list[Any]) -> None:
        self.keyed = keyed
        # The list this index describes; an owner checks it is still the list it reads.
        self.items = items
        self.by_key: dict[str, dict[str, Any]] = {}
        self.slots: dict[str, int] = {}
        self.positions_checked = False
        for slot, item in enumerate(items):
            key = self.require_key(item, context=context)
            if key in self.by_key:
                msg = f"{context}: two items have the key {key!r}"
                raise FlowOperationValidationError(msg)
            self.by_key[key] = item
            self.slots[key] = slot

    def require_positions(self, *, context: str) -> None:
        """Check positions the first time a write addresses this list."""
        if not self.positions_checked:
            for item in self.items:
                self.require_position(item, context=context)
            self.positions_checked = True

    def copy(self, items: list[Any]) -> ListIndex:
        """This index for ``items``, a copy of the list it describes."""
        index = ListIndex.__new__(ListIndex)
        index.keyed = self.keyed
        index.items = items
        index.slots = dict(self.slots)
        index.repeated = dict(self.repeated)
        index.keyless = self.keyless
        index.unpositioned = self.unpositioned
        return index

    def require_position(self, item: dict[str, Any], *, context: str) -> None:
        """Check that a list item carries a finite numeric position."""
        position = item.get(self.keyed.position)
        if isinstance(position, bool) or not isinstance(position, (int, float)) or not is_finite_number(position):
            msg = f"{context}: a list item's {self.keyed.position} must be a finite number"
            raise FlowOperationValidationError(msg)

    def add(self, item: dict[str, Any], *, context: str) -> None:
        """Append an item whose key is not in the list yet."""
        key = self.require_key(item, context=context)
        self.require_position(item, context=context)
        self.slots[key] = len(self.items)
        self.by_key[key] = item
        self.items.append(item)

    def remove(self, key: str) -> dict[str, Any]:
        """Remove the item with ``key``, which must exist, and return it."""
        item = self.by_key.pop(key)
        slot = self.slots.pop(key)
        last = self.items.pop()
        if slot < len(self.items):
            self.items[slot] = last
            self.slots[self.keyed.key_of(last)] = slot
        return item

    def replace(self, key: str, item: dict[str, Any], *, context: str) -> dict[str, Any]:
        """Replace the item with ``key`` by ``item``, which carries the same key, and return the old item."""
        old = self.by_key[key]
        self.require_position(item, context=context)
        self.items[self.slots[key]] = item
        self.by_key[key] = item
        return old
