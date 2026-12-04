"""Command-line interface: read commands on STDIN, write replies on STDOUT.

Each command produces at least one line of output, and STDOUT is flushed
after every reply so programs piping commands in (like Gradebot) see the
answer immediately. A ``> `` prompt is shown only in an interactive terminal.
"""

from __future__ import annotations

import sys
from typing import TextIO

from .database import Database, ExitRequested


def run(db: Database, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    """Run the read-eval-print loop until EXIT or end of input."""
    interactive = stdin.isatty()
    while True:
        if interactive:
            stdout.write("> ")
            stdout.flush()
        line = stdin.readline()
        if not line:  # EOF
            break
        try:
            replies = db.execute_line(line)
        except ExitRequested:
            break
        for reply in replies:
            stdout.write(reply + "\n")
        stdout.flush()


def main(path: str = "data.db") -> int:
    """Entry point: open the database in the current directory and serve."""
    db = Database(path)
    try:
        run(db)
    except KeyboardInterrupt:
        pass
    finally:
        db.close()
    return 0
