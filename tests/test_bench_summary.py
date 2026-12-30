"""`run.py summary` over several run dirs sums them; with one dir, behaves as before."""
import json
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "benchmarks" / "agentic"
sys.path.insert(0, str(BENCH))

import run  # noqa: E402


def _rec(task: str, arm: str, rep: int, correct: bool, tokens: int) -> dict:
    return {"task": task, "arm": arm, "rep": rep, "correct": correct, "tokens": tokens,
            "cost_usd": 0.5, "tool_calls": 3, "seconds": 60.0}


def _run_dir(tmp_path: Path, name: str, recs: list[dict], started: str, reps: int = 2) -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "meta.json").write_text(json.dumps(
        {"started": started, "model": "sonnet", "effort": None, "reps": reps,
         "arms": ["baseline", "cognoia"], "bare": False}), encoding="utf-8")
    (d / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    return d


def test_one_dir_writes_summary_md(tmp_path: Path, capsys) -> None:
    d = _run_dir(tmp_path, "r1", [_rec("t1", "baseline", 0, True, 100),
                                  _rec("t1", "baseline", 1, False, 200)], "20260101-000000")
    run.summary([d])
    out = capsys.readouterr().out
    assert "1/2" in out  # one correct out of two runs
    assert (d / "summary.md").exists()
    assert (d / "summary.md").read_text(encoding="utf-8") in out


def test_several_dirs_are_summed_without_writing(tmp_path: Path, capsys) -> None:
    d1 = _run_dir(tmp_path, "r1", [_rec("t1", "baseline", 0, True, 100)], "20260101-000000")
    d2 = _run_dir(tmp_path, "r2", [_rec("t1", "baseline", 0, False, 300)], "20260102-000000")
    run.summary([d1, d2])
    out = capsys.readouterr().out
    assert "1/2" in out        # one correct out of the two runs, summed
    assert "200" in out        # tok mean = (100 + 300) / 2
    assert str(d1) in out and str(d2) in out  # both dirs named in the title
    assert not (d1 / "summary.md").exists()
    assert not (d2 / "summary.md").exists()