"""Markdown tables for the README from results/summary.json (CI compares them with the README)."""

from __future__ import annotations

import json
from pathlib import Path

SCENARIOS = ["exact", "freetext", "split", "price_small", "partial_receipt", "price_large", "extra_line",
             "prior_invoice", "bank_changed", "duplicate"]


def report(results: Path) -> str:
    sums = json.loads((results / "summary.json").read_text())
    out = ["| Configuration | Correct outcome | Correct outcome and reason | Wrong posts | Needless reviews | Lines assigned right "
           "| Wrong assignments (of them posted) | LLM calls | LLM cost (USD) | LLM latency median / p95 (s) |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for s in sums:
        lat = f"{s['llm_ms_median'] / 1000:.1f} / {s['llm_ms_p95'] / 1000:.1f}" if s["llm_calls"] else "-"
        out.append(f"| {s['config']} | {s['outcome_correct']}/{s['cases']} | {s['correct']}/{s['cases']} | {s['wrong_posts']} | "
                   f"{s['needless_reviews']}/{s['expected_posted']} | {s['lines_right']}/{s['lines']} | "
                   f"{s['wrong_assignments']} ({s['wrong_assignments_posted']}) | {s['llm_calls']} | "
                   f"{s['llm_cost_usd']:.4f} | {lat} |")
    out += ["", "| Scenario | " + " | ".join(s["config"] for s in sums) + " |",
            "|---|" + "---|" * len(sums)]
    for sc in SCENARIOS:
        out.append(f"| {sc} | " + " | ".join(s["by_scenario"].get(sc, "-") for s in sums) + " |")
    return "\n".join(out) + "\n"
