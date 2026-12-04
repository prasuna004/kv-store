"""The database engine: command handling, transactions and expiration.

How a write flows through the system
------------------------------------
1. A command handler (e.g. ``_cmd_set``) validates its arguments.
2. It builds a *log record* such as ``["SET", key, value]`` and calls
   ``_write(record)``.
3. ``_write`` applies the record to the in-memory index with
   ``apply_record`` and appends it to ``data.db``.

On startup the exact same ``apply_record`` function replays every record in
``data.db``, so the live path and the recovery path can never disagree.

Transactions
------------
``BEGIN`` takes a private copy of the index. Commands inside the transaction
read from and write to that copy (so you can read your own writes) and their
log records are buffered in memory. ``COMMIT`` writes the whole buffer to disk
in one append and swaps the copy in; ``ABORT`` just throws the copy away.

Expiration
----------
Keys store an absolute expiry time in milliseconds. Expiry is *lazy*: when a
command touches an expired key it is deleted on the spot (and, like Redis
does for its AOF, a ``DEL`` is appended to the log so replay stays consistent).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .index import Entry, SortedIndex
from .parser import ParseError, tokenize
from .storage import AppendLog, Record

WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"
NOT_INTEGER = "ERR value is not an integer or out of range"


class CommandError(Exception):
    """A user-facing error; its message is printed as the command's reply."""


class ExitRequested(Exception):  # noqa: N818 - it's a signal, not an error
    """Raised by the EXIT command to stop the REPL."""


# --------------------------------------------------------------------------
# Applying log records to an index (shared by live writes and replay)
# --------------------------------------------------------------------------
def apply_record(index: SortedIndex, record: Record) -> None:
    """Apply one log record to ``index``.

    Records were validated before they were written, but replay is defensive
    anyway: a record that no longer makes sense is ignored rather than
    crashing startup.
    """
    op, args = record[0], record[1:]

    if op == "SET" and len(args) == 2:
        index.put(args[0], str(args[1]))  # a plain SET clears any TTL
    elif op == "DEL":
        for key in args:
            index.remove(key)
    elif op == "PEXPIREAT" and len(args) == 2:
        entry = index.get(args[0])
        if entry is not None:
            entry.expires_at = int(args[1])
    elif op == "PERSIST" and len(args) == 1:
        entry = index.get(args[0])
        if entry is not None:
            entry.expires_at = None
    elif op == "INCRBY" and len(args) == 2:
        entry = index.get(args[0])
        if entry is None:
            index.put(args[0], str(int(args[1])))
        elif isinstance(entry.value, str):
            entry.value = str(int(entry.value) + int(args[1]))  # keeps the TTL
    elif op == "HSET" and len(args) == 3:
        entry = index.get(args[0])
        if entry is None:
            entry = index.put(args[0], SortedIndex())
        if isinstance(entry.value, SortedIndex):
            entry.value.put(args[1], args[2])
    elif op in ("LPUSH", "RPUSH") and len(args) >= 2:
        entry = index.get(args[0])
        if entry is None:
            entry = index.put(args[0], [])
        if isinstance(entry.value, list):
            for item in args[1:]:
                if op == "LPUSH":
                    entry.value.insert(0, item)
                else:
                    entry.value.append(item)
    elif op in ("LPOP", "RPOP") and len(args) == 1:
        entry = index.get(args[0])
        if entry is not None and isinstance(entry.value, list) and entry.value:
            entry.value.pop(0 if op == "LPOP" else -1)
            if not entry.value:  # Redis deletes a list once it's empty
                index.remove(args[0])
    elif op == "FLUSHDB":
        index.clear()


def _parse_int(text: str) -> int:
    """Parse a signed integer argument or raise a user-facing error."""
    try:
        return int(text)
    except ValueError:
        raise CommandError(NOT_INTEGER) from None


def _arity(args: list[str], name: str, minimum: int, maximum: int | None = None) -> None:
    """Check the number of arguments a command received."""
    if len(args) < minimum or (maximum is not None and len(args) > maximum):
        raise CommandError(f"ERR wrong number of arguments for '{name.lower()}' command")


class Database:
    """A persistent key-value store backed by an append-only log."""

    def __init__(self, path: str = "data.db", clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._log = AppendLog(path)
        self._index = SortedIndex()
        # While a transaction is open these hold its private index and the
        # records waiting to be written on COMMIT.
        self._txn_index: SortedIndex | None = None
        self._txn_records: list[Record] = []

        for record in self._log.replay():
            apply_record(self._index, record)

    # ------------------------------------------------------------- internals
    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    @property
    def in_transaction(self) -> bool:
        return self._txn_index is not None

    @property
    def _active(self) -> SortedIndex:
        """The index commands should read from / write to right now."""
        return self._txn_index if self._txn_index is not None else self._index

    def _write(self, record: Record) -> None:
        """Apply a record and persist it (or buffer it inside a transaction)."""
        apply_record(self._active, record)
        if self.in_transaction:
            self._txn_records.append(record)
        else:
            self._log.append([record])

    def _lookup(self, key: str) -> Entry | None:
        """Find a live key, lazily deleting it if it has expired."""
        entry = self._active.get(key)
        if entry is not None and entry.expires_at is not None and entry.expires_at <= self._now_ms():
            self._write(["DEL", key])
            return None
        return entry

    def _lookup_typed(self, key: str, kind: type) -> Entry | None:
        """Like ``_lookup`` but raises WRONGTYPE if the value isn't ``kind``."""
        entry = self._lookup(key)
        if entry is not None and not isinstance(entry.value, kind):
            raise CommandError(WRONGTYPE)
        return entry

    def close(self) -> None:
        self._log.close()

    # ------------------------------------------------------------ public API
    def execute_line(self, line: str) -> list[str]:
        """Tokenize and run one line of input, returning the reply lines."""
        try:
            tokens = tokenize(line)
        except ParseError as exc:
            return [f"ERR {exc}"]
        if not tokens:
            return []
        return self.execute(tokens[0], tokens[1:])

    def execute(self, command: str, args: list[str]) -> list[str]:
        """Run a command by name. Unknown commands produce an error reply."""
        name = command.upper()
        handler = getattr(self, f"_cmd_{name.lower()}", None) if name.isalpha() else None
        if handler is None:
            return [f"ERR unknown command '{command}'"]
        try:
            return handler(name, args)
        except CommandError as exc:
            return [str(exc)]

    # ============================================================ commands
    # Every handler takes (name, args) and returns a list of output lines.
    # A missing value is printed as an empty line.

    # ---- basic ---------------------------------------------------------
    def _cmd_set(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2)
        # Allow unquoted values containing spaces: SET k hello world
        self._write(["SET", args[0], " ".join(args[1:])])
        return ["OK"]

    def _cmd_get(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        entry = self._lookup_typed(args[0], str)
        return [entry.value if entry else ""]

    def _cmd_exit(self, name: str, args: list[str]) -> list[str]:
        raise ExitRequested

    _cmd_quit = _cmd_exit

    # ---- deletion & existence ------------------------------------------
    def _cmd_del(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1)
        removed = 0
        for key in args:
            if self._lookup(key) is not None:
                self._write(["DEL", key])
                removed += 1
        return [str(removed)]

    def _cmd_exists(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1)
        return [str(sum(1 for key in args if self._lookup(key) is not None))]

    # ---- multi-ops -----------------------------------------------------
    def _cmd_mset(self, name: str, args: list[str]) -> list[str]:
        if not args or len(args) % 2:
            raise CommandError("ERR wrong number of arguments for 'mset' command")
        for i in range(0, len(args), 2):
            self._write(["SET", args[i], args[i + 1]])
        return ["OK"]

    def _cmd_mget(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1)
        lines = []
        for key in args:
            entry = self._lookup(key)
            # Like Redis, a non-string value reads as missing in MGET.
            lines.append(entry.value if entry and isinstance(entry.value, str) else "")
        return lines

    # ---- expiration ----------------------------------------------------
    def _cmd_expire(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2, 2)
        seconds = _parse_int(args[1])
        if self._lookup(args[0]) is None:
            return ["0"]
        if seconds <= 0:  # an expiry in the past deletes the key immediately
            self._write(["DEL", args[0]])
        else:
            self._write(["PEXPIREAT", args[0], self._now_ms() + seconds * 1000])
        return ["1"]

    def _cmd_ttl(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        entry = self._lookup(args[0])
        if entry is None:
            return ["-2"]  # key does not exist (or has expired)
        if entry.expires_at is None:
            return ["-1"]  # key exists but has no TTL
        remaining_ms = entry.expires_at - self._now_ms()
        return [str((remaining_ms + 999) // 1000)]  # round up to whole seconds

    def _cmd_persist(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        entry = self._lookup(args[0])
        if entry is None or entry.expires_at is None:
            return ["0"]
        self._write(["PERSIST", args[0]])
        return ["1"]

    # ---- range queries -------------------------------------------------
    def _cmd_range(self, name: str, args: list[str]) -> list[str]:
        """RANGE <start> <end>: keys in [start, end], "" = unbounded, then END."""
        _arity(args, name, 2, 2)
        start = args[0] or None
        end = args[1] or None
        keys = [entry.key for entry in self._active.range(start, end) if self._lookup(entry.key) is not None]
        return [*keys, "END"]

    # ---- transactions --------------------------------------------------
    def _cmd_begin(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 0, 0)
        if self.in_transaction:
            raise CommandError("ERR transaction already in progress")
        self._txn_index = self._index.copy()
        self._txn_records = []
        return ["OK"]

    def _cmd_commit(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 0, 0)
        if self._txn_index is None:
            raise CommandError("ERR no transaction in progress")
        self._log.append(self._txn_records)  # one durable write for the block
        self._index = self._txn_index
        self._txn_index, self._txn_records = None, []
        return ["OK"]

    def _cmd_abort(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 0, 0)
        if self._txn_index is None:
            raise CommandError("ERR no transaction in progress")
        self._txn_index, self._txn_records = None, []
        return ["OK"]

    _cmd_rollback = _cmd_abort

    # ---- hashes --------------------------------------------------------
    def _cmd_hset(self, name: str, args: list[str]) -> list[str]:
        """HSET <hash> <field> <value> [<field> <value> ...] -> new field count."""
        if len(args) < 3 or len(args) % 2 == 0:
            raise CommandError("ERR wrong number of arguments for 'hset' command")
        entry = self._lookup_typed(args[0], SortedIndex)
        added = 0
        for i in range(1, len(args), 2):
            if entry is None or entry.value.get(args[i]) is None:
                added += 1
            self._write(["HSET", args[0], args[i], args[i + 1]])
            entry = self._active.get(args[0])
        return [str(added)]

    def _cmd_hget(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2, 2)
        entry = self._lookup_typed(args[0], SortedIndex)
        field = entry.value.get(args[1]) if entry else None
        return [field.value if field else ""]

    def _cmd_hgetall(self, name: str, args: list[str]) -> list[str]:
        """Prints field, value, field, value, ... one per line."""
        _arity(args, name, 1, 1)
        entry = self._lookup_typed(args[0], SortedIndex)
        if entry is None or len(entry.value) == 0:
            return [""]
        lines: list[str] = []
        for field in entry.value:
            lines.extend((field.key, field.value))
        return lines

    # ---- lists ---------------------------------------------------------
    def _push(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2)
        self._lookup_typed(args[0], list)
        self._write([name, *args])
        return [str(len(self._active.get(args[0]).value))]

    def _cmd_lpush(self, name: str, args: list[str]) -> list[str]:
        return self._push(name, args)

    def _cmd_rpush(self, name: str, args: list[str]) -> list[str]:
        return self._push(name, args)

    def _pop(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        entry = self._lookup_typed(args[0], list)
        if entry is None or not entry.value:
            return [""]
        item = entry.value[0 if name == "LPOP" else -1]
        self._write([name, args[0]])
        return [item]

    def _cmd_lpop(self, name: str, args: list[str]) -> list[str]:
        return self._pop(name, args)

    def _cmd_rpop(self, name: str, args: list[str]) -> list[str]:
        return self._pop(name, args)

    def _cmd_llen(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        entry = self._lookup_typed(args[0], list)
        return [str(len(entry.value) if entry else 0)]

    def _cmd_lrange(self, name: str, args: list[str]) -> list[str]:
        """LRANGE <key> <start> <stop>; negative indexes count from the end."""
        _arity(args, name, 3, 3)
        start, stop = _parse_int(args[1]), _parse_int(args[2])
        entry = self._lookup_typed(args[0], list)
        items = entry.value if entry else []
        length = len(items)
        if start < 0:
            start = max(length + start, 0)
        if stop < 0:
            stop = length + stop
        stop = min(stop, length - 1)
        if start > stop:
            return [""]
        return items[start : stop + 1]

    # ---- counters ------------------------------------------------------
    def _incr_by(self, key: str, delta: int) -> list[str]:
        entry = self._lookup_typed(key, str)
        current = _parse_int(entry.value) if entry else 0
        self._write(["INCRBY", key, delta])
        return [str(current + delta)]

    def _cmd_incr(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        return self._incr_by(args[0], 1)

    def _cmd_decr(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 1, 1)
        return self._incr_by(args[0], -1)

    def _cmd_incrby(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2, 2)
        return self._incr_by(args[0], _parse_int(args[1]))

    def _cmd_decrby(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 2, 2)
        return self._incr_by(args[0], -_parse_int(args[1]))

    # ---- management ----------------------------------------------------
    def _cmd_flushdb(self, name: str, args: list[str]) -> list[str]:
        _arity(args, name, 0, 0)
        self._write(["FLUSHDB"])
        return ["OK"]
