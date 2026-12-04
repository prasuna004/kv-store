"""Unit tests for the database engine (commands, persistence, transactions)."""

import os
import tempfile
import unittest

from kvstore.database import Database


class FakeClock:
    """A controllable clock so TTL tests don't have to sleep."""

    def __init__(self, start=1_000_000.0):
        self.now = start

    def __call__(self):
        return self.now


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "data.db")
        self.clock = FakeClock()
        self.db = self.open()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def open(self):
        return Database(self.path, clock=self.clock)

    def restart(self):
        self.db.close()
        self.db = self.open()

    def run_cmd(self, line):
        return self.db.execute_line(line)


class BasicTest(DatabaseTestCase):
    def test_set_get(self):
        self.assertEqual(self.run_cmd("SET a hello"), ["OK"])
        self.assertEqual(self.run_cmd("GET a"), ["hello"])

    def test_overwrite(self):
        self.run_cmd("SET a 1")
        self.run_cmd("SET a 2")
        self.assertEqual(self.run_cmd("GET a"), ["2"])

    def test_missing_key_is_empty_line(self):
        self.assertEqual(self.run_cmd("GET nope"), [""])

    def test_commands_are_case_insensitive(self):
        self.run_cmd("set a 1")
        self.assertEqual(self.run_cmd("get a"), ["1"])

    def test_unknown_command(self):
        self.assertTrue(self.run_cmd("FOO")[0].startswith("ERR"))

    def test_wrong_arity(self):
        self.assertTrue(self.run_cmd("GET")[0].startswith("ERR"))

    def test_data_file_created(self):
        self.run_cmd("SET a 1")
        self.assertTrue(os.path.exists(self.path))


class PersistenceTest(DatabaseTestCase):
    def test_values_survive_restart(self):
        self.run_cmd("SET a 1")
        self.run_cmd("SET a 2")
        self.run_cmd("SET b 3")
        self.run_cmd("DEL b")
        self.run_cmd("RPUSH l x y")
        self.run_cmd("HSET h f v")
        self.run_cmd("INCR n")
        self.restart()
        self.assertEqual(self.run_cmd("GET a"), ["2"])
        self.assertEqual(self.run_cmd("GET b"), [""])
        self.assertEqual(self.run_cmd("LRANGE l 0 -1"), ["x", "y"])
        self.assertEqual(self.run_cmd("HGET h f"), ["v"])
        self.assertEqual(self.run_cmd("GET n"), ["1"])

    def test_log_is_append_only(self):
        self.run_cmd("SET a 1")
        size_before = os.path.getsize(self.path)
        self.run_cmd("SET a 2")
        self.assertGreater(os.path.getsize(self.path), size_before)

    def test_torn_last_line_is_ignored(self):
        self.run_cmd("SET a 1")
        self.db.close()
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write('["SET", "b", "brok')  # simulate a crash mid-write
        self.db = self.open()
        self.assertEqual(self.run_cmd("GET a"), ["1"])
        self.run_cmd("SET c 3")
        self.restart()
        self.assertEqual(self.run_cmd("GET c"), ["3"])


class DeleteExistsTest(DatabaseTestCase):
    def test_del_and_exists(self):
        self.run_cmd("SET k v")
        self.assertEqual(self.run_cmd("EXISTS k"), ["1"])
        self.assertEqual(self.run_cmd("DEL k"), ["1"])
        self.assertEqual(self.run_cmd("EXISTS k"), ["0"])
        self.assertEqual(self.run_cmd("DEL k"), ["0"])
        self.assertEqual(self.run_cmd("GET k"), [""])


class MultiTest(DatabaseTestCase):
    def test_mset_mget(self):
        self.assertEqual(self.run_cmd("MSET a 1 b 2"), ["OK"])
        self.assertEqual(self.run_cmd("MGET b a zzz"), ["2", "1", ""])

    def test_mset_odd_args(self):
        self.assertTrue(self.run_cmd("MSET a 1 b")[0].startswith("ERR"))


class TTLTest(DatabaseTestCase):
    def test_expire_and_ttl(self):
        self.run_cmd("SET k v")
        self.assertEqual(self.run_cmd("TTL k"), ["-1"])
        self.assertEqual(self.run_cmd("EXPIRE k 10"), ["1"])
        self.assertEqual(self.run_cmd("TTL k"), ["10"])
        self.clock.now += 4
        self.assertEqual(self.run_cmd("TTL k"), ["6"])
        self.clock.now += 6
        self.assertEqual(self.run_cmd("GET k"), [""])
        self.assertEqual(self.run_cmd("TTL k"), ["-2"])

    def test_expire_missing_key(self):
        self.assertEqual(self.run_cmd("EXPIRE nope 5"), ["0"])

    def test_set_clears_ttl(self):
        self.run_cmd("SET k v")
        self.run_cmd("EXPIRE k 5")
        self.run_cmd("SET k w")
        self.assertEqual(self.run_cmd("TTL k"), ["-1"])

    def test_expiry_survives_restart(self):
        self.run_cmd("SET k v")
        self.run_cmd("EXPIRE k 5")
        self.restart()
        self.assertEqual(self.run_cmd("GET k"), ["v"])
        self.clock.now += 5
        self.restart()
        self.assertEqual(self.run_cmd("GET k"), [""])

    def test_expired_key_can_be_reused_as_list(self):
        self.run_cmd("SET k v")
        self.run_cmd("EXPIRE k 1")
        self.clock.now += 2
        self.assertEqual(self.run_cmd("RPUSH k a"), ["1"])
        self.restart()
        self.assertEqual(self.run_cmd("LRANGE k 0 -1"), ["a"])


class RangeTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.run_cmd("MSET a 1 b 2 c 3 d 4 e 5")

    def test_bounded(self):
        self.assertEqual(self.run_cmd("RANGE b d"), ["b", "c", "d", "END"])

    def test_open_start(self):
        self.assertEqual(self.run_cmd('RANGE "" c'), ["a", "b", "c", "END"])

    def test_open_end(self):
        self.assertEqual(self.run_cmd('RANGE d ""'), ["d", "e", "END"])

    def test_empty_result(self):
        self.assertEqual(self.run_cmd("RANGE x z"), ["END"])


class TransactionTest(DatabaseTestCase):
    def test_read_your_writes_then_abort(self):
        self.run_cmd("BEGIN")
        self.run_cmd("SET k v")
        self.assertEqual(self.run_cmd("GET k"), ["v"])
        self.assertEqual(self.run_cmd("ABORT"), ["OK"])
        self.assertEqual(self.run_cmd("GET k"), [""])

    def test_commit_persists(self):
        self.run_cmd("BEGIN")
        self.run_cmd("SET k v")
        self.run_cmd("RPUSH l a")
        self.assertEqual(self.run_cmd("COMMIT"), ["OK"])
        self.restart()
        self.assertEqual(self.run_cmd("GET k"), ["v"])
        self.assertEqual(self.run_cmd("LRANGE l 0 -1"), ["a"])

    def test_uncommitted_writes_not_on_disk(self):
        self.run_cmd("BEGIN")
        self.run_cmd("SET k v")
        self.restart()  # simulates a crash before COMMIT
        self.assertEqual(self.run_cmd("GET k"), [""])

    def test_commit_without_begin(self):
        self.assertTrue(self.run_cmd("COMMIT")[0].startswith("ERR"))

    def test_nested_begin_rejected(self):
        self.run_cmd("BEGIN")
        self.assertTrue(self.run_cmd("BEGIN")[0].startswith("ERR"))


class HashTest(DatabaseTestCase):
    def test_hset_hget_hgetall(self):
        self.assertEqual(self.run_cmd("HSET h f1 v1"), ["1"])
        self.assertEqual(self.run_cmd("HSET h f2 v2"), ["1"])
        self.assertEqual(self.run_cmd("HSET h f1 v1b"), ["0"])
        self.assertEqual(self.run_cmd("HGET h f1"), ["v1b"])
        self.assertEqual(self.run_cmd("HGET h nope"), [""])
        self.assertEqual(self.run_cmd("HGETALL h"), ["f1", "v1b", "f2", "v2"])

    def test_wrong_type(self):
        self.run_cmd("SET s v")
        self.assertTrue(self.run_cmd("HSET s f v")[0].startswith("WRONGTYPE"))
        self.run_cmd("HSET h f v")
        self.assertTrue(self.run_cmd("GET h")[0].startswith("WRONGTYPE"))


class ListTest(DatabaseTestCase):
    def test_push_range_pop(self):
        self.assertEqual(self.run_cmd("LPUSH l item1"), ["1"])
        self.assertEqual(self.run_cmd("RPUSH l item2"), ["2"])
        self.assertEqual(self.run_cmd("LPUSH l item3"), ["3"])
        self.assertEqual(self.run_cmd("LRANGE l 0 -1"), ["item3", "item1", "item2"])
        self.assertEqual(self.run_cmd("LRANGE l 1 1"), ["item1"])
        self.assertEqual(self.run_cmd("LRANGE l -2 -1"), ["item1", "item2"])
        self.assertEqual(self.run_cmd("LPOP l"), ["item3"])
        self.assertEqual(self.run_cmd("RPOP l"), ["item2"])
        self.restart()
        self.assertEqual(self.run_cmd("LRANGE l 0 -1"), ["item1"])

    def test_empty_list(self):
        self.assertEqual(self.run_cmd("LRANGE nope 0 -1"), [""])
        self.assertEqual(self.run_cmd("LPOP nope"), [""])


class CounterTest(DatabaseTestCase):
    def test_incr_decr(self):
        self.assertEqual(self.run_cmd("INCR c"), ["1"])
        self.assertEqual(self.run_cmd("INCR c"), ["2"])
        self.assertEqual(self.run_cmd("DECR c"), ["1"])
        self.assertEqual(self.run_cmd("DECR c"), ["0"])
        self.assertEqual(self.run_cmd("DECR c"), ["-1"])

    def test_incr_non_integer(self):
        self.run_cmd("SET c abc")
        self.assertTrue(self.run_cmd("INCR c")[0].startswith("ERR"))

    def test_incr_keeps_ttl(self):
        self.run_cmd("SET c 5")
        self.run_cmd("EXPIRE c 10")
        self.run_cmd("INCR c")
        self.assertEqual(self.run_cmd("TTL c"), ["10"])


class FlushTest(DatabaseTestCase):
    def test_flushdb(self):
        self.run_cmd("MSET a 1 b 2")
        self.assertEqual(self.run_cmd("FLUSHDB"), ["OK"])
        self.assertEqual(self.run_cmd("GET a"), [""])
        self.restart()
        self.assertEqual(self.run_cmd("GET b"), [""])
        self.assertEqual(self.run_cmd('RANGE "" ""'), ["END"])


if __name__ == "__main__":
    unittest.main()
