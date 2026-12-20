"""_TokenizerAdapter works on both tokenizers APIs: 0.x (encode on Tokenizer) and 1.x (compile())."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass

import pytest

from cognoia.memory_engine.embeddings import _TokenizerAdapter

VOCAB = {"<s>": 0, "<pad>": 1, "</s>": 2, "a": 10, "b": 11, "c": 12}


@dataclass
class _Enc:
    ids: list[int]


def _encode(text: str, max_length: int | None) -> _Enc:
    ids = [0, *(VOCAB[w] for w in text.split()), 2]
    if max_length is not None and len(ids) > max_length:
        ids = [*ids[: max_length - 1], 2]
    return _Enc(ids)


class _LegacyTokenizer:
    """0.x: encode_batch, no_padding and enable_truncation live on Tokenizer."""

    def __init__(self) -> None:
        self.max_length: int | None = None
        self.padded = True

    @classmethod
    def from_file(cls, path: str) -> _LegacyTokenizer:
        return cls()

    def token_to_id(self, token: str) -> int | None:
        return VOCAB.get(token)

    def no_padding(self) -> None:
        self.padded = False

    def enable_truncation(self, max_length: int) -> None:
        self.max_length = max_length

    def encode_batch(self, texts: list[str]) -> list[_Enc]:
        assert not self.padded
        return [_encode(t, self.max_length) for t in texts]


@dataclass
class _Truncation:
    max_length: int


class _Compiled:
    def token_to_id(self, token: str) -> int | None:
        return VOCAB.get(token)

    def encode_batch(self, texts: list[str], padding: object = None, truncation: _Truncation | None = None):
        assert padding is None
        return [_encode(t, truncation.max_length if truncation else None) for t in texts]


class _NewTokenizer:
    """1.x: Tokenizer only builds; encoding is on the CompiledTokenizer from compile()."""

    @classmethod
    def from_file(cls, path: str) -> _NewTokenizer:
        return cls()

    def compile(self) -> _Compiled:
        return _Compiled()


@pytest.mark.parametrize(
    "api",
    [
        {"Tokenizer": _LegacyTokenizer},
        {"Tokenizer": _NewTokenizer, "Truncation": _Truncation},
    ],
    ids=["tokenizers-0.x", "tokenizers-1.x"],
)
def test_adapter_encodes_the_same_on_both_apis(monkeypatch: pytest.MonkeyPatch, api: dict) -> None:
    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(**api))
    tok = _TokenizerAdapter("tokenizer.json")
    assert tok.token_to_id("<pad>") == 1
    assert tok.token_to_id("missing") is None
    assert tok.encode_ids(["a b", "a b c a b c"], 5) == [[0, 10, 11, 2], [0, 10, 11, 12, 2]]
