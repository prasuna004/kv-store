"""Append-only persistence for the key-value store.

Every mutation is written to ``data.db`` as one line of JSON, e.g.::

    ["SET", "name", "Ada"]
    ["PEXPIREAT", "name", 1765000000000]
    ["DEL", "name"]

The file is only ever appended to, never rewritten. On startup the log is
replayed from top to bottom to rebuild the in-memory index, so the final state
is exactly the state that existed when the program last ran.

Each append is flushed and ``fsync``-ed before the command returns, so a
crash (or ``kill -9``) right after a reply still keeps the write.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator

Record = list  # A log record: [OPERATION, arg1, arg2, ...]


class AppendLog:
    """A durable, append-only log of JSON records."""

    def __init__(self, path: str) -> None:
        self.path = path
        # Opening in append mode creates the file if it doesn't exist yet.
        self._file = open(path, "a+", encoding="utf-8")  # noqa: SIM115
        self._repair_torn_tail()

    def _repair_torn_tail(self) -> None:
        """Make sure the file ends with a newline.

        If the program crashed in the middle of writing a line, the next append
        would otherwise be glued onto the broken line and both would be lost.
        """
        size = os.path.getsize(self.path)
        if size == 0:
            return
        with open(self.path, "rb") as raw:
            raw.seek(size - 1)
            if raw.read(1) != b"\n":
                self._file.write("\n")
                self._file.flush()

    def replay(self) -> Iterator[Record]:
        """Yield every valid record in the log, oldest first.

        Lines that can't be parsed (e.g. a half-written line from a crash) are
        skipped instead of aborting startup.
        """
        with open(self.path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, list) and record and isinstance(record[0], str):
                    yield record

    def append(self, records: list[Record]) -> None:
        """Durably append one or more records as a single write."""
        if not records:
            return
        payload = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records)
        self._file.write(payload)
        self._file.flush()
        os.fsync(self._file.fileno())

    def close(self) -> None:
        """Close the underlying file."""
        if not self._file.closed:
            self._file.close()
