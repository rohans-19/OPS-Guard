from types import SimpleNamespace

import pytest

from opsguard.bench import run as run_cli
from opsguard.bench.convert import split_for


def _family(split):
    return next(f"family-{i}" for i in range(1000) if split_for(f"family-{i}") == split)


CASES = tuple(SimpleNamespace(id=f"case-{s}", task=_family(s)) for s in ("dev", "val", "test"))


def ids(cases):
    return [case.id for case in cases]


def test_default_is_development_only():
    assert ids(run_cli.split_cases(CASES, None, provider="groq")) == ["case-dev"]


def test_validation_must_be_asked_for():
    assert ids(run_cli.split_cases(CASES, ["dev", "val"], provider="ollama")) == ["case-dev", "case-val"]


@pytest.mark.parametrize("splits", [["test"], ["all"], ["dev", "test"]])
def test_real_model_never_reaches_the_test_split(splits):
    with pytest.raises(SystemExit, match="sealed until Gate G3"):
        run_cli.split_cases(CASES, splits, provider="groq")


def test_scripted_test_split_must_use_harness_validation():
    with pytest.raises(SystemExit, match="--split all"):
        run_cli.split_cases(CASES, ["test"], provider="scripted")


def test_scripted_harness_validation_sees_every_case():
    assert ids(run_cli.split_cases(CASES, ["all"], provider="scripted")) == ids(CASES)
    with pytest.raises(SystemExit, match="cannot be combined"):
        run_cli.split_cases(CASES, ["all", "dev"], provider="scripted")


def test_empty_selection_is_an_error_not_an_empty_run():
    with pytest.raises(SystemExit, match="no selected case"):
        run_cli.split_cases(CASES[2:], ["dev"], provider="scripted")


def test_cli_refuses_a_real_model_on_the_default_selector_corpus(tmp_path, monkeypatch):
    # The selector suite has no development family today, so a default live run
    # must stop before any model or provider key is touched.
    monkeypatch.chdir(run_cli.Path(__file__).resolve().parents[2])
    with pytest.raises(SystemExit, match="no selected case"):
        run_cli.main(["--output", str(tmp_path / "x"), "--provider", "groq", "--model", "m"])
    assert not (tmp_path / "x").exists()
