"""Unit tests for the hand-written sorted-array index."""

import unittest

from kvstore.index import SortedIndex


class SortedIndexTest(unittest.TestCase):
    def test_put_and_get(self):
        index = SortedIndex()
        index.put("b", "2")
        index.put("a", "1")
        self.assertEqual(index.get("a").value, "1")
        self.assertEqual(index.get("b").value, "2")
        self.assertIsNone(index.get("zzz"))

    def test_last_write_wins(self):
        index = SortedIndex()
        index.put("k", "old")
        index.put("k", "new")
        self.assertEqual(index.get("k").value, "new")
        self.assertEqual(len(index), 1)

    def test_keys_stay_sorted(self):
        index = SortedIndex()
        for key in ["m", "c", "x", "a", "q"]:
            index.put(key, key)
        self.assertEqual([e.key for e in index], ["a", "c", "m", "q", "x"])

    def test_remove(self):
        index = SortedIndex()
        index.put("a", "1")
        self.assertTrue(index.remove("a"))
        self.assertFalse(index.remove("a"))
        self.assertIsNone(index.get("a"))

    def test_range_inclusive_and_unbounded(self):
        index = SortedIndex()
        for key in "abcde":
            index.put(key, key)
        self.assertEqual([e.key for e in index.range("b", "d")], ["b", "c", "d"])
        self.assertEqual([e.key for e in index.range(None, "c")], ["a", "b", "c"])
        self.assertEqual([e.key for e in index.range("d", None)], ["d", "e"])
        self.assertEqual([e.key for e in index.range("bb", "cc")], ["c"])

    def test_copy_is_deep(self):
        index = SortedIndex()
        index.put("list", ["x"])
        clone = index.copy()
        clone.get("list").value.append("y")
        clone.put("new", "1")
        self.assertEqual(index.get("list").value, ["x"])
        self.assertIsNone(index.get("new"))


if __name__ == "__main__":
    unittest.main()
