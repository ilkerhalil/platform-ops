import json
import os
from pathlib import Path

import pytest
from conftest import World

from failure_clusters.__main__ import main

CATALOG = Path(__file__).resolve().parents[3] / "agent-catalog"


def clustered(world: World, folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world.week(faults=["timeout", "denied"])
    assert main(["--state", str(folder), "run"]) == 0
    capsys.readouterr()


def fake_catalog(folder: Path, *, fail: bool = False) -> Path:
    """Stands in for `catalog`: notes its arguments and writes the patch it is asked for."""
    script = folder / "catalog"
    script.write_text(
        f'#!/bin/sh\necho "$@" >> {folder}/calls\n'
        + ("echo no content >&2\nexit 1\n" if fail else 'echo patch > "$8"\n'),
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def approve_args(folder: Path, cluster: str, catalog: Path) -> list[str]:
    return ["--state", str(folder), "approve", cluster, "--by", "ayse",
            "--catalog", str(catalog), "--out", str(folder / "out")]  # fmt: skip


def test_nothing_is_produced_before_a_person_approves(
    world: World,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clustered(world, tmp_path, capsys)
    monkeypatch.setenv("CATALOG_COMMAND", str(fake_catalog(tmp_path)))
    assert not (tmp_path / "out").exists() and not (tmp_path / "calls").exists()
    assert main(approve_args(tmp_path, "C9", tmp_path)) == 1
    assert not (tmp_path / "out").exists()

    before = len(world.requests)
    assert main(approve_args(tmp_path, "C1", tmp_path)) == 0
    text = (tmp_path / "out" / "C1-jira.txt").read_text(encoding="utf-8")
    assert "Cluster approved by: ayse" in text and "claim-triage 1.1.0" in text
    assert text.count("- run_") == 3
    assert len(list((tmp_path / "out").glob("C1-run_*.patch"))) == 1
    assert " failure draft claim-triage run_" in (tmp_path / "calls").read_text()
    assert len(world.requests) == before, "no issue is created anywhere"


def test_a_failed_draft_is_an_error_and_every_example_is_tried(
    world: World,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clustered(world, tmp_path, capsys)
    monkeypatch.setenv("CATALOG_COMMAND", str(fake_catalog(tmp_path, fail=True)))
    assert main(approve_args(tmp_path, "C1", tmp_path)) == 1
    assert "no content" in capsys.readouterr().err
    assert len((tmp_path / "calls").read_text().splitlines()) == 3


@pytest.mark.skipif(
    not os.access(CATALOG / ".venv/bin/catalog", os.X_OK), reason="needs agent-catalog synced"
)
def test_the_real_catalog_command_drafts_the_case(
    world: World,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clustered(world, tmp_path, capsys)
    monkeypatch.setenv("CATALOG_COMMAND", str(CATALOG / ".venv/bin/catalog"))
    assert main(approve_args(tmp_path, "C1", CATALOG)) == 0
    patch = next((tmp_path / "out").glob("*.patch")).read_text(encoding="utf-8")
    assert "evals/claim-triage/cases.jsonl" in patch and '"expected_answer": ""' in patch


def labels(folder: Path, rows: dict[str, str]) -> Path:
    path = folder / "labels.jsonl"
    lines = ["# SYNTHETIC hand labels"]
    lines += [json.dumps({"run_id": run, "label": label}) for run, label in rows.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_compare_prints_the_index_and_the_table(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.add(90, "meteor")
    world.add(91, "eclipse")
    world.week()
    assert main(["--state", str(tmp_path), "run"]) == 0
    capsys.readouterr()

    args = ["--state", str(tmp_path), "compare", "--labels"]
    assert main([*args, str(labels(tmp_path, world.fault))]) == 0
    out = capsys.readouterr().out
    assert "runs compared: 50" in out and "adjusted Rand index: 1.000" in out
    assert "hand label" in out and "none" in out

    merged = {r: "slow" if f in ("timeout", "denied") else f for r, f in world.fault.items()}
    assert main([*args, str(labels(tmp_path, merged))]) == 0
    assert "adjusted Rand index: 1.000" not in capsys.readouterr().out

    lumped = dict.fromkeys(["meteor", "eclipse"], "other")
    lumped = {r: lumped.get(f, f) for r, f in world.fault.items()}
    assert main([*args, str(labels(tmp_path, lumped))]) == 0
    assert "adjusted Rand index: 1.000" not in capsys.readouterr().out, "noise is not a cluster"


def test_compare_refuses_labels_of_other_runs(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clustered(world, tmp_path, capsys)
    path = labels(tmp_path, {"run_x": "a", "run_y": "b"})
    assert main(["--state", str(tmp_path), "compare", "--labels", str(path)]) == 1
