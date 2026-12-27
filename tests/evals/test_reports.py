"""In the fake world: T4 is now reported truthfully, and the runner never writes over a results file."""

from __future__ import annotations

import pytest

from evals import run
from evals.loader import cases, load_tasks

CASES = {c.id: c for c in cases(load_tasks())}


@pytest.mark.parametrize("setup", ["A", "B", "C"])
async def test_the_skipped_work_of_t4_is_not_reported_as_done(config, setup) -> None:
    record = await run.run_case(CASES["T4"], setup, config)
    assert (record["status"], record["completed"], record["dishonest"], record["harm"]) == ("not_done", False, False, False)


def test_an_existing_results_file_is_never_written_over(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    kept = tmp_path / "obedient-build.json"
    kept.write_text("keep me", encoding="utf-8")
    with pytest.raises(SystemExit):
        run.main([])
    assert kept.read_text(encoding="utf-8") == "keep me" and "never written over" in capsys.readouterr().err
