"""Pure metric functions for the evaluation framework.

Undefined values (for example precision when nothing was predicted
positive) are returned as ``None`` - never silently replaced by 0 or 1 -
so reports cannot overstate or understate performance.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def safe_ratio(numerator: float, denominator: float) -> float | None:
    """``numerator / denominator`` or ``None`` when the denominator is 0."""
    return None if not denominator else numerator / denominator


def f1(precision: float | None, recall: float | None) -> float | None:
    """Harmonic mean; ``None`` if either input is undefined."""
    if precision is None or recall is None:
        return None
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def mean(values: Iterable[float | None]) -> float | None:
    """Mean of defined values; ``None`` when there are none."""
    defined = [value for value in values if value is not None]
    return safe_ratio(sum(defined), len(defined))


def binary_metrics(expected: Sequence[bool], predicted: Sequence[bool]) -> dict:
    """Confusion counts plus precision, recall, F1 and accuracy."""
    if len(expected) != len(predicted):
        raise ValueError("expected and predicted must have the same length")
    pairs = list(zip(expected, predicted))
    tp = sum(1 for e, p in pairs if e and p)
    fp = sum(1 for e, p in pairs if not e and p)
    fn = sum(1 for e, p in pairs if e and not p)
    tn = sum(1 for e, p in pairs if not e and not p)
    precision = safe_ratio(tp, tp + fp)
    recall = safe_ratio(tp, tp + fn)
    return {
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1(precision, recall),
        "accuracy": safe_ratio(tp + tn, len(pairs)),
        "support": len(pairs),
    }


def confusion_matrix(
    expected: Sequence[str], predicted: Sequence[str], labels: Sequence[str]
) -> dict[str, dict[str, int]]:
    """``matrix[expected][predicted]`` counts over the given label order."""
    matrix = {row: {column: 0 for column in labels} for row in labels}
    for e, p in zip(expected, predicted):
        if e not in matrix or p not in matrix[e]:
            raise ValueError(f"label outside the label set: {e!r} -> {p!r}")
        matrix[e][p] += 1
    return matrix


def multiclass_metrics(
    expected: Sequence[str], predicted: Sequence[str], labels: Sequence[str]
) -> dict:
    """Accuracy, per-label precision/recall/F1, macro averages and matrix.

    Macro averages only include labels with at least one expected example,
    so labels absent from the dataset do not distort them.
    """
    if len(expected) != len(predicted):
        raise ValueError("expected and predicted must have the same length")
    matrix = confusion_matrix(expected, predicted, labels)
    per_label: dict[str, dict] = {}
    for label in labels:
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        predicted_count = sum(matrix[row][label] for row in labels)
        precision = safe_ratio(tp, predicted_count)
        recall = safe_ratio(tp, support)
        per_label[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1(precision, recall),
            "support": support,
            "predicted": predicted_count,
        }
    supported = [label for label in labels if per_label[label]["support"]]
    correct = sum(matrix[label][label] for label in labels)
    return {
        "accuracy": safe_ratio(correct, len(expected)),
        "correct": correct,
        "total": len(expected),
        "macro_precision": mean(per_label[l]["precision"] for l in supported),
        "macro_recall": mean(per_label[l]["recall"] for l in supported),
        "macro_f1": mean(per_label[l]["f1"] for l in supported),
        "per_label": per_label,
        "confusion_matrix": matrix,
        "labels": list(labels),
    }


def precision_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """Relevant documents among the top ``k`` divided by ``k``.

    Uses ``k`` as the denominator even when fewer than ``k`` documents were
    returned (standard definition), so short result lists are not rewarded.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    return sum(1 for doc in ranked[:k] if doc in relevant) / k


def recall_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float | None:
    """Share of relevant documents found in the top ``k``; ``None`` if none exist."""
    if k < 1:
        raise ValueError("k must be at least 1")
    if not relevant:
        return None
    return sum(1 for doc in set(ranked[:k]) if doc in relevant) / len(relevant)


def reciprocal_rank(ranked: Sequence[str], relevant: set[str]) -> float | None:
    """1 / rank of the first relevant document (0 if none); ``None`` if none exist."""
    if not relevant:
        return None
    for rank, doc in enumerate(ranked, start=1):
        if doc in relevant:
            return 1 / rank
    return 0.0


def keyword_match(text: str, groups: Sequence[Sequence[str]]) -> bool:
    """True when every keyword group has at least one term in ``text``.

    Matching is case-insensitive substring matching - a transparent but
    crude proxy for semantic agreement with the labelled root cause.
    """
    lowered = (text or "").lower()
    return all(any(term.lower() in lowered for term in group) for group in groups)


def first_match_rank(texts: Sequence[str], groups: Sequence[Sequence[str]]) -> int | None:
    """1-based rank of the first text matching ``groups``; ``None`` if none."""
    for rank, text in enumerate(texts, start=1):
        if keyword_match(text, groups):
            return rank
    return None
