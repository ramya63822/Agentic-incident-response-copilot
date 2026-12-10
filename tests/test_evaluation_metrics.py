import pytest

from incident_copilot import evaluation_metrics as m


def test_binary_metrics_counts_and_rates():
    result = m.binary_metrics(
        [True, True, True, False, False], [True, True, False, True, False]
    )

    assert (result["true_positives"], result["false_positives"],
            result["false_negatives"], result["true_negatives"]) == (2, 1, 1, 1)
    assert result["precision"] == pytest.approx(2 / 3)
    assert result["recall"] == pytest.approx(2 / 3)
    assert result["f1"] == pytest.approx(2 / 3)
    assert result["accuracy"] == pytest.approx(3 / 5)


def test_undefined_metrics_are_none_not_zero():
    result = m.binary_metrics([False, False], [False, False])

    assert result["precision"] is None
    assert result["recall"] is None
    assert result["f1"] is None
    assert result["accuracy"] == 1.0


def test_f1_edge_cases():
    assert m.f1(0.0, 0.0) == 0.0
    assert m.f1(None, 1.0) is None
    assert m.f1(1.0, 0.5) == pytest.approx(2 / 3)


def test_mean_ignores_undefined():
    assert m.mean([1.0, None, 0.0]) == 0.5
    assert m.mean([None]) is None
    assert m.mean([]) is None


def test_multiclass_metrics_and_confusion_matrix():
    labels = ["a", "b", "c"]
    result = m.multiclass_metrics(["a", "a", "b", "b"], ["a", "b", "b", "b"], labels)

    assert result["accuracy"] == 0.75
    assert result["confusion_matrix"]["a"] == {"a": 1, "b": 1, "c": 0}
    assert result["per_label"]["a"]["precision"] == 1.0
    assert result["per_label"]["a"]["recall"] == 0.5
    assert result["per_label"]["b"]["precision"] == pytest.approx(2 / 3)
    assert result["per_label"]["c"] == {
        "precision": None, "recall": None, "f1": None, "support": 0, "predicted": 0,
    }
    # Label "c" has no support, so it is excluded from macro averages.
    assert result["macro_recall"] == pytest.approx((0.5 + 1.0) / 2)


def test_multiclass_rejects_unknown_labels_and_length_mismatch():
    with pytest.raises(ValueError):
        m.multiclass_metrics(["a"], ["z"], ["a"])
    with pytest.raises(ValueError):
        m.multiclass_metrics(["a"], [], ["a"])


def test_precision_and_recall_at_k():
    ranked = ["x", "r1", "y", "r2"]
    relevant = {"r1", "r2"}

    assert m.precision_at_k(ranked, relevant, 1) == 0.0
    assert m.precision_at_k(ranked, relevant, 2) == 0.5
    assert m.recall_at_k(ranked, relevant, 2) == 0.5
    assert m.recall_at_k(ranked, relevant, 4) == 1.0
    # K is the denominator even when fewer documents are returned.
    assert m.precision_at_k(["r1"], relevant, 3) == pytest.approx(1 / 3)
    assert m.recall_at_k(ranked, set(), 3) is None
    with pytest.raises(ValueError):
        m.precision_at_k(ranked, relevant, 0)


def test_reciprocal_rank():
    assert m.reciprocal_rank(["x", "r"], {"r"}) == 0.5
    assert m.reciprocal_rank(["x"], {"r"}) == 0.0
    assert m.reciprocal_rank(["x"], set()) is None


def test_keyword_matching():
    groups = [["pool"], ["exhaust", "saturat"]]

    assert m.keyword_match("Connection POOL saturated", groups)
    assert not m.keyword_match("pool is fine", groups)
    assert m.first_match_rank(["db down", "pool exhausted"], groups) == 2
    assert m.first_match_rank(["nothing"], groups) is None
