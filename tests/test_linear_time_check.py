"""Positive and negative controls for the linear-time check in conftest (Flow fbc43bb9).

The check must pass linear work and fail quadratic work at the sizes the redact tests use, whatever the host's load.
"""

import pytest


def _linear(text: str) -> int:
    return sum(1 for _ in text)


def _quadratic(text: str) -> int:
    k = 0
    for i in range(0, len(text), 8):
        k += text.count("a", i)  # rescans the tail at each step: quadratic in len(text)
    return k


def test_the_check_passes_linear_work(scales_linearly):
    scales_linearly(lambda n: "ab" * n, _linear, n=20_000)


def test_the_check_fails_quadratic_work(scales_linearly):
    with pytest.raises(AssertionError, match="superlinear"):
        scales_linearly(lambda n: "ab" * n, _quadratic, n=4_000)
