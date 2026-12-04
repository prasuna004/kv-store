"""Turns a raw input line into a list of tokens."""

from __future__ import annotations


class ParseError(ValueError):
    """Raised when a line can't be tokenized (e.g. unbalanced quotes)."""


def tokenize(line: str) -> list[str]:
    """Split ``line`` into tokens, honouring quotes."""
    tokens: list[str] = []
    i, n = 0, len(line)
    while i < n:
        # Skip whitespace between tokens.
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break

        if line[i] in "\"'":
            quote = line[i]
            i += 1
            chars: list[str] = []
            while i < n and line[i] != quote:
                if line[i] == "\\" and i + 1 < n:
                    i += 1  # take the escaped character literally
                chars.append(line[i])
                i += 1
            if i >= n:
                raise ParseError("unbalanced quotes")
            i += 1  # skip the closing quote
            tokens.append("".join(chars))
        else:
            start = i
            while i < n and not line[i].isspace():
                i += 1
            tokens.append(line[start:i])
    return tokens
