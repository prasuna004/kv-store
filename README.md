# Simple Key-Value Store

A persistent key-value database for the command line, written in Python 3 (standard library only).
All writes go to an append-only log (`data.db`), and the log is replayed on startup to rebuild the in-memory index.

## Running

```bash
python3 main.py
```

Type commands on STDIN; replies are printed on STDOUT, one per line. Commands are case-insensitive.
Values containing spaces can be quoted: `SET greeting "hello world"`.

## Commands

| Command | Reply |
|---|---|
| `SET <key> <value>` | `OK` |
| `GET <key>` | the value, or an empty line if the key is missing |
| `DEL <key> [key ...]` | number of keys removed |
| `EXISTS <key> [key ...]` | number of keys that exist |
| `MSET <k1> <v1> [k2 v2 ...]` | `OK` |
| `MGET <k1> [k2 ...]` | one line per key (empty line if missing) |
| `EXPIRE <key> <seconds>` | `1` if the TTL was set, `0` if the key doesn't exist |
| `TTL <key>` | seconds left, `-1` if no TTL, `-2` if the key doesn't exist |
| `PERSIST <key>` | `1` if a TTL was removed, otherwise `0` |
| `RANGE <start> <end>` | keys with `start <= key <= end` in lexicographic order, then `END`. Use `""` for an open bound. |
| `BEGIN` / `COMMIT` / `ABORT` | `OK` |
| `HSET <hash> <field> <value> [field value ...]` | number of new fields |
| `HGET <hash> <field>` | the value, or an empty line |
| `HGETALL <hash>` | field and value on alternating lines |
| `LPUSH` / `RPUSH <key> <value> [value ...]` | new length of the list |
| `LPOP` / `RPOP <key>` | the removed element, or an empty line |
| `LRANGE <key> <start> <stop>` | elements one per line (negative indexes count from the end) |
| `LLEN <key>` | length of the list |
| `INCR` / `DECR <key>` | the new value |
| `INCRBY` / `DECRBY <key> <n>` | the new value |
| `FLUSHDB` | `OK` (deletes every key) |
| `EXIT` | closes the program (end of input also exits) |

Errors are printed as a single line starting with `ERR` or `WRONGTYPE`.

## Design

```
main.py              entry point
kvstore/
  cli.py             REPL: reads STDIN, writes STDOUT, flushes after every reply
  parser.py          splits a line into tokens (supports "quoted values")
  database.py        command handlers, transactions, lazy expiration
  index.py           hand-written sorted-array index with binary search
  storage.py         append-only log: write + flush + fsync, replay on startup
tests/               unit tests and black-box tests that run main.py as a process
```

**Index.** No built-in dict or map is used for the index. `SortedIndex` keeps entries in an array sorted by key and finds
them with binary search, so lookups take O(log n) and `RANGE` is a simple walk through the array. Writing an existing key
updates its entry in place, so the last write wins.

**Persistence.** Every change is appended to `data.db` as one JSON line, such as `["SET","name","Ada"]`, then flushed
and `fsync`-ed before the reply is printed, so a write survives even a `kill -9`. On startup each line is replayed in
order through the same `apply_record` function the live code uses. A half-written last line (from a crash) is skipped.

**Transactions.** `BEGIN` works on a private copy of the index and buffers log records in memory. `COMMIT` writes the
whole buffer in one append and swaps the copy in. `ABORT` throws the copy away, and nothing reaches the disk.

**Expiration.** TTLs are stored as absolute timestamps. An expired key is removed the next time a command touches it, and
a `DEL` is logged at that moment (Redis does the same in its append-only file).

## Development

```bash
python3 -m unittest discover -s tests -v   # run the tests
ruff check . && ruff format --check .      # lint and formatting
```

GitHub Actions (`.github/workflows/ci.yml`) runs the lint, format check and tests on every push.
