"""Unit tests for the command tokenizer."""

import unittest

from kvstore.parser import ParseError, tokenize


class TokenizeTest(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(tokenize("SET a 1\n"), ["SET", "a", "1"])

    def test_extra_whitespace(self):
        self.assertEqual(tokenize("  GET   key  "), ["GET", "key"])

    def test_empty_line(self):
        self.assertEqual(tokenize("   \n"), [])

    def test_quoted_value_with_spaces(self):
        self.assertEqual(tokenize('SET g "hello world"'), ["SET", "g", "hello world"])

    def test_empty_quoted_string(self):
        self.assertEqual(tokenize('RANGE "" c'), ["RANGE", "", "c"])

    def test_escape_inside_quotes(self):
        self.assertEqual(tokenize(r'SET q "say \"hi\""'), ["SET", "q", 'say "hi"'])

    def test_apostrophe_inside_word(self):
        self.assertEqual(tokenize("SET k don't"), ["SET", "k", "don't"])

    def test_unbalanced_quotes(self):
        with self.assertRaises(ParseError):
            tokenize('SET k "oops')


if __name__ == "__main__":
    unittest.main()
