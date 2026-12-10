import pytest

from factory.usage import is_rate_limited, parse_aider_tokens, parse_aider_tokens_split


@pytest.mark.parametrize("text, expected", [
    ("HTTP 429 Too Many Requests", True),
    ("litellm.RateLimitError: slow", True),
    ("rate limit reached", True),
    ("rate_limit_exceeded", True),
    ("failed after 14290 ms", False),
    ("line 4290", False),
    ("", False),
])
def test_is_rate_limited(text, expected):
    assert is_rate_limited(text) is expected


def test_parse_aider_tokens_split_sums_lines_with_k_suffix():
    text = "Tokens: 1.5k sent, 200 received.\nnoise\nTokens: 2k sent, 1,000 received."
    assert parse_aider_tokens_split(text) == (3500, 1200)
    assert parse_aider_tokens(text) == 4700
