"""Run the evaluation framework and export JSON/CSV results.

Usage (project root, virtual environment active)::

    python run_evaluation.py                     # rule-based + retrieval + offline mock LLM
    python run_evaluation.py --skip-retrieval    # no embedding model / ChromaDB needed
    python run_evaluation.py --llm skip          # rule-based metrics only
    python run_evaluation.py --llm live          # real Groq calls (needs GROQ_API_KEY)
    python run_evaluation.py --dataset data/evaluation/holdout_scenarios.json --llm skip
    python run_evaluation.py --baseline path/to/old/results.json   # print metric deltas

Results are written to ``data/evaluation/results/`` (override with
``--output-dir`` or ``IRC_EVALUATION_RESULTS_DIR``).
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from incident_copilot.evaluation_dataset import DATASET_PATH, MOCK_RESPONSES_PATH
from incident_copilot.evaluation_runner import (
    DEFAULT_K_VALUES,
    LLM_LIVE,
    LLM_OFFLINE,
    LLM_SKIPPED,
    compare_results,
    export_results,
    results_dir,
    run_evaluation,
    summary_rows,
)

LLM_CHOICES = {"offline": LLM_OFFLINE, "live": LLM_LIVE, "skip": LLM_SKIPPED}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", default=str(DATASET_PATH),
                        help="Labelled scenario file (default: data/evaluation/scenarios.json).")
    parser.add_argument("--mocks", default=str(MOCK_RESPONSES_PATH),
                        help="Mock LLM responses for offline mode.")
    parser.add_argument("--skip-retrieval", action="store_true",
                        help="Do not evaluate retrieval (skips loading the embedding model).")
    parser.add_argument("--llm", choices=sorted(LLM_CHOICES), default="offline",
                        help="LLM evaluation mode (default: offline mock responses).")
    parser.add_argument("--k", type=int, nargs="+", default=list(DEFAULT_K_VALUES),
                        help="K values for Precision@K / Recall@K.")
    parser.add_argument("--output-dir", default=None,
                        help="Output directory (default: data/evaluation/results).")
    parser.add_argument("--baseline", default=None,
                        help="Earlier results.json to compare against (writes comparison.csv).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if any(k < 1 for k in args.k):
        raise SystemExit("--k values must be at least 1")
    results = run_evaluation(
        dataset_path=args.dataset,
        mocks_path=args.mocks,
        include_retrieval=not args.skip_retrieval,
        llm_mode=LLM_CHOICES[args.llm],
        k_values=tuple(sorted(set(args.k))),
    )
    output_dir = Path(args.output_dir or results_dir())
    paths = export_results(results, output_dir)

    for note in results["metadata"]["notes"]:
        print(f"NOTE: {note}")
    if results["llm"].get("note"):
        print(f"NOTE: {results['llm']['note']}")
    retrieval = results["rule_based"]["retrieval"]
    if retrieval.get("status") != "completed":
        print(f"Retrieval: {retrieval['status']} - {retrieval.get('reason')}")
    print()

    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        if baseline["metadata"]["dataset"]["sha256"] != results["metadata"]["dataset"]["sha256"]:
            print("WARNING: baseline used a different dataset; deltas are not comparable.")
        rows = compare_results(baseline, results)
        paths["comparison_csv"] = output_dir / "comparison.csv"
        with paths["comparison_csv"].open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, ["section", "metric", "baseline", "current", "delta"])
            writer.writeheader()
            writer.writerows(rows)
        for row in rows:
            print(f"{row['section']:<45} {row['metric']:<42} "
                  f"{row['baseline']:>8} -> {row['current']:>8}  {row['delta']}")
    else:
        for row in summary_rows(results):
            print(f"{row['section']:<45} {row['metric']:<42} {row['value']}")
    print()
    for name, path in paths.items():
        print(f"Wrote {name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
