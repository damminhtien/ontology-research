"""Scheduled vehicle reference refresh planning and LaunchAgent configuration."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import manage_vehicle_reference_schedule as schedule
import refresh_vehicle_reference as refresh
import run_vehicle_reference_update as update_runner
from run_vehicle_reference_update import (
    AIS_SOURCE_ID,
    FAA_SOURCE_ID,
    ICAO_SOURCE_IDS,
    REFERENCE_RESOLUTION_SOURCE_ID,
    _available_sources,
    _display_command,
    _run,
    build_update_commands,
)


def _commands(root: Path, sources: set[str]) -> list[list[str]]:
    return build_update_commands(
        python="/project/.venv/bin/python",
        root=root,
        database_url="postgresql:///ontology_research",
        available_sources=sources,
        max_records=500,
        timeout=60,
        retries=2,
        backoff_seconds=5,
    )


def test_update_plan_refreshes_bounded_wikidata_and_rebuilds_candidate_crosswalks(tmp_path):
    mirror_source_id = ICAO_SOURCE_IDS[1]
    commands = _commands(
        tmp_path,
        {AIS_SOURCE_ID, FAA_SOURCE_ID, mirror_source_id, "urn:source:wikidata"},
    )

    builders = commands[:3]
    assert all("refresh_vehicle_reference.py" in command[1] for command in builders)
    assert [command[command.index("--builder") + 1] for command in builders] == [
        "maritime",
        "aviation",
        "specifications",
    ]
    assert all("--source" not in command or "wikidata" in command for command in builders)
    assert "--max-entities" in builders[2]

    crosswalks = [
        command
        for command in commands
        if any("build_reference_crosswalks.py" in argument for argument in command)
    ]
    assert len(crosswalks) == 3
    assert AIS_SOURCE_ID in crosswalks[0]
    assert "concept" in crosswalks[0]
    assert [command[command.index("--source-id") + 1] for command in crosswalks[1:]] == [
        FAA_SOURCE_ID,
        mirror_source_id,
    ]
    assert all("vehicle-model" in command for command in crosswalks[1:])


def test_update_plan_recognizes_official_icao_source_id(tmp_path):
    source_id = ICAO_SOURCE_IDS[0]
    commands = _commands(tmp_path, {source_id, "urn:source:wikidata"})

    crosswalks = [
        command
        for command in commands
        if any("build_reference_crosswalks.py" in argument for argument in command)
    ]
    assert len(crosswalks) == 1
    assert crosswalks[0][crosswalks[0].index("--source-id") + 1] == source_id

    diffs = [
        command
        for command in commands
        if any("diff_vehicle_reference.py" in argument for argument in command)
    ]
    assert [command[command.index("--source-id") + 1] for command in diffs] == [
        "urn:source:wikidata",
        REFERENCE_RESOLUTION_SOURCE_ID,
    ]
    assert "project_vehicle_reference.py" in commands[-2][1]
    assert "vehicle_reference_status.py" in commands[-1][1]


def test_update_plan_does_not_fetch_edition_or_unlicensed_icao_data(tmp_path):
    commands = _commands(tmp_path, {"urn:source:wikidata"})

    assert len(commands[:3]) == 3
    assert not any(
        "build_reference_crosswalks.py" in argument for command in commands for argument in command
    )
    assert not any("--source" in command and "ais" in command for command in commands)
    assert not any("icao-file" in " ".join(command) for command in commands)


def test_source_manifest_discovery_reads_only_registered_source_ids(tmp_path):
    manifest_dir = tmp_path / "sources" / "source-hash"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps({"source_id": "urn:source:wikidata"}), encoding="utf-8"
    )

    assert _available_sources(tmp_path) == {"urn:source:wikidata"}


def test_update_projects_valid_last_good_snapshots_after_source_refresh_failure(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "reference"
    source_ids = {
        AIS_SOURCE_ID,
        FAA_SOURCE_ID,
        ICAO_SOURCE_IDS[1],
        "urn:source:wikidata",
        REFERENCE_RESOLUTION_SOURCE_ID,
    }
    for index, source_id in enumerate(sorted(source_ids)):
        source_dir = root / "sources" / f"source-{index}"
        source_dir.mkdir(parents=True)
        (source_dir / "manifest.json").write_text(
            json.dumps({"source_id": source_id}), encoding="utf-8"
        )

    executed = []

    def run_command(command, *, deadline):
        del deadline
        executed.append(command)
        if "refresh_vehicle_reference.py" in command[1]:
            builder = command[command.index("--builder") + 1]
            return int(builder == "maritime")
        return 0

    monkeypatch.setattr(update_runner, "_run", run_command)
    monkeypatch.setattr(
        update_runner.sys,
        "argv",
        ["run_vehicle_reference_update.py", "--root", str(root)],
    )

    result = update_runner.main()

    assert result == 1
    assert any("build_reference_crosswalks.py" in command[1] for command in executed)
    assert any("project_vehicle_reference.py" in command[1] for command in executed)
    assert any("vehicle_reference_status.py" in command[1] for command in executed)
    output = capsys.readouterr()
    assert "maritime" in output.err
    assert "last-known-good snapshots" in output.err
    assert "were projected" in output.err


def test_scheduler_command_display_hides_database_url():
    command = ["python", "project_vehicle_reference.py", "--database-url", "postgresql://u:p@h/db"]

    rendered = _display_command(command)

    assert "u:p" not in rendered
    assert "<configured database URL>" in rendered


def test_launch_agent_runs_weekly_without_run_at_load(tmp_path):
    plist = schedule.build_launch_agent(
        repo_root=tmp_path / "repo",
        python=tmp_path / "repo" / ".venv" / "bin" / "python",
        reference_root=tmp_path / "reference",
        database_url="postgresql:///ontology_research",
    )

    assert plist["StartCalendarInterval"] == {"Weekday": 1, "Hour": 3, "Minute": 15}
    assert plist["RunAtLoad"] is False
    assert plist["ProgramArguments"][0].endswith("/.venv/bin/python")
    assert plist["ProgramArguments"][-1] == "postgresql:///ontology_research"


def test_launch_agent_preserves_virtualenv_python_symlink(tmp_path):
    repo = tmp_path / "repo"
    interpreter = repo / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    target = tmp_path / "base-python"
    target.touch()
    interpreter.symlink_to(target)

    plist = schedule.build_launch_agent(
        repo_root=repo,
        python=interpreter,
        reference_root=tmp_path / "reference",
        database_url="postgresql:///ontology_research",
    )

    assert plist["ProgramArguments"][0] == interpreter.as_posix()
    assert plist["ProgramArguments"][0] != target.as_posix()


def test_scheduler_rejects_embedded_database_passwords():
    assert schedule._contains_password("postgresql://user:secret@localhost/db")
    assert schedule._contains_password("host=localhost dbname=ontology password=secret")
    assert not schedule._contains_password("postgresql:///ontology_research")


def test_refresh_wrapper_resolves_specification_builder(tmp_path, monkeypatch):
    invoked = []
    monkeypatch.setattr(
        refresh.subprocess,
        "run",
        lambda command, **kwargs: (
            invoked.append(command) or type("Result", (), {"returncode": 0})()
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "refresh_vehicle_reference.py",
            "--builder",
            "specifications",
            "--root",
            str(tmp_path),
            "--",
            "--max-entities",
            "2",
        ],
    )

    assert refresh.main() == 0
    assert "build_vehicle_specifications.py" in invoked[0][1]
    assert invoked[0][invoked[0].index("--max-entities") + 1] == "2"


def test_update_runner_kills_command_process_group_at_deadline():
    started = time.monotonic()

    result = _run(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        deadline=started + 0.1,
    )

    assert result == 124
    assert time.monotonic() - started < 5
