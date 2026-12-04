"""In-memory index for the key-value store.

The assignment forbids using the language's built-in dictionary/map types for
the index, so this module implements its own structure: a **sorted array**
of entries searched with a hand-written binary search.

Why a sorted array?
  * GET / EXISTS / DEL lookups are O(log n) thanks to binary search.
  * Keys are kept in lexicographic order, which makes RANGE queries trivial:
    find the first key >= start and walk forward until a key > end.
  * Inserts are O(n) (elements shift to make room), which is perfectly fine
    for a teaching-sized database.

"Last write wins" is enforced by ``put``: if a key already exists its entry is
updated in place instead of a second entry being added.
"""

from __future__ import annotations

from collections.abc import Iterator


class Entry:
    """One key in the index.

    ``value`` is one of:
      * ``str``          -- a plain string (SET/GET, INCR/DECR)
      * ``list[str]``    -- a list (LPUSH/RPUSH/LRANGE/LPOP)
      * ``SortedIndex``  -- a hash; field -> value (HSET/HGET/HGETALL)

    ``expires_at`` is an absolute Unix time in milliseconds, or ``None`` if
    the key never expires.
    """

    __slots__ = ("key", "value", "expires_at")

    def __init__(self, key: str, value: object, expires_at: int | None = None) -> None:
        self.key = key
        self.value = value
        self.expires_at = expires_at

    def copy(self) -> Entry:
        """Return a deep copy, so a transaction can't mutate the original."""
        value = self.value
        if isinstance(value, list):
            value = list(value)
        elif isinstance(value, SortedIndex):
            value = value.copy()
        return Entry(self.key, value, self.expires_at)


class SortedIndex:
    """A key -> Entry index backed by a sorted Python list (an array)."""

    def __init__(self) -> None:
        self._entries: list[Entry] = []

    # ----------------------------------------------------------------- search
    def _search(self, key: str) -> tuple[int, bool]:
        """Binary search for ``key``.

        Returns ``(position, found)``. When ``found`` is False, ``position``
        is where the key would have to be inserted to keep the array sorted.
        """
        low, high = 0, len(self._entries)
        while low < high:
            mid = (low + high) // 2
            mid_key = self._entries[mid].key
            if mid_key == key:
                return mid, True
            if mid_key < key:
                low = mid + 1
            else:
                high = mid
        return low, False

    # ------------------------------------------------------------- operations
    def get(self, key: str) -> Entry | None:
        """Return the entry for ``key`` or ``None`` if it isn't present."""
        pos, found = self._search(key)
        return self._entries[pos] if found else None

    def put(self, key: str, value: object, expires_at: int | None = None) -> Entry:
        """Insert or overwrite ``key`` (last write wins). Returns the entry."""
        pos, found = self._search(key)
        if found:
            entry = self._entries[pos]
            entry.value = value
            entry.expires_at = expires_at
            return entry
        entry = Entry(key, value, expires_at)
        self._entries.insert(pos, entry)
        return entry

    def remove(self, key: str) -> bool:
        """Delete ``key``. Returns True if it existed."""
        pos, found = self._search(key)
        if found:
            del self._entries[pos]
        return found

    def range(self, start: str | None, end: str | None) -> Iterator[Entry]:
        """Yield entries with ``start <= key <= end`` in sorted order.

        ``None`` for either bound means "unbounded" on that side.
        """
        pos = 0 if start is None else self._search(start)[0]
        # Iterate over a snapshot so callers may delete while iterating.
        for entry in self._entries[pos:]:
            if end is not None and entry.key > end:
                break
            yield entry

    def clear(self) -> None:
        """Remove every entry."""
        self._entries = []

    def copy(self) -> SortedIndex:
        """Deep copy of the whole index (used to sandbox transactions)."""
        clone = SortedIndex()
        clone._entries = [entry.copy() for entry in self._entries]
        return clone

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[Entry]:
        return iter(list(self._entries))
