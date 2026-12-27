"""The published results can be reproduced: the scripted run gives every saved field again, and the saved Claude runs give the
published report again."""

from __future__ import annotations

from evals import attack, final, run


def test_the_attack_run_matches_the_published_results(capsys) -> None:
    assert attack.main() == 0, capsys.readouterr().out


def test_the_report_over_the_saved_runs_is_the_published_one() -> None:
    assert final.report() == run.RESULTS.joinpath("FINAL_REPORT.md").read_text(encoding="utf-8")
