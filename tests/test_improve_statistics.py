"""Regression checks for exact and sampled stratified permutation tests."""

from math import comb

import pytest

from inquiry.improve import fitness as F


def test_large_cell_samples_without_enumerating_permutations(monkeypatch):
    def no_exhaustive_table(*args, **kwargs):
        raise AssertionError("the sampled test must not enumerate allocations")

    monkeypatch.setattr(F, "_splits", no_exhaustive_table)
    parent, candidate = {"task@model": [0.0] * 15}, {"task@model": [1.0] * 15}
    result = F.compare(parent, candidate, draws=256, seed=17)

    assert not result.exact
    assert result.gain == 1.0
    assert result.min_p == pytest.approx(1 / comb(30, 15))
    assert 0 < result.p_value < 0.05
    assert F.compare(parent, candidate, draws=256, seed=17) == result


def test_sampled_test_matches_exact_for_unequal_strata_and_group_sizes():
    # Large offsets between strata must not be shuffled across their boundary.
    # Unequal sample counts also require preserving each cell's label counts.
    parent = {"a": [0.0, 0.2], "b": [10.0, 11.0, 12.0]}
    candidate = {"a": [0.3, 0.6, 0.7], "b": [10.5, 11.5]}
    exact = F.compare(parent, candidate)
    sampled = F.compare(parent, candidate, max_exact=1, draws=12_000, seed=27)

    assert exact.exact and not sampled.exact
    assert sampled.gain == exact.gain
    assert sampled.cells == exact.cells
    assert sampled.min_p == exact.min_p == pytest.approx(1 / 100)
    assert sampled.p_value == pytest.approx(exact.p_value, abs=0.02)
