"""Guard the historical upgrade path and the production container entrypoint."""

import os
import subprocess
from pathlib import Path

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder


@pytest.mark.django_db
def test_older_install_can_migrate_after_django_q_upgrade():
    # Before django-q2 added 0019, existing sites had 0018 and app migration 0050.
    # Simulate their recorder state inside this test's rollback-only transaction.
    recorder = MigrationRecorder(connection)
    recorder.migration_qs.filter(
        app="django_q", name__gt="0018_task_success_index"
    ).delete()
    recorder.migration_qs.filter(app="toxtempass", name__gte="0051").delete()
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    target = ("toxtempass", "0053_personal_mcp_grant")
    plan = executor.migration_plan([target])
    assert [migration.name for migration, backwards in plan if not backwards] == [
        "0051_restore_toxtemp_v1_wording",
        "0052_withdraw_toxtemp_v1_wording",
        target[1],
    ]


@pytest.mark.skipif(os.name != "posix", reason="Container entrypoint uses sh")
def test_deployment_warning_prevents_migrations(tmp_path):
    script = Path(__file__).resolve().parents[2] / "django_startup.sh"
    result = subprocess.run(
        [
            "sh",
            "-c",
            """
        sleep() { :; }
        python3() { echo "$*"; return 1; }
        . "$1"
        """,
            "sh",
            str(script),
        ],
        cwd=tmp_path,
        env={"DJANGO_DEBUG": "false"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "manage.py check --deploy --fail-level WARNING" in result.stdout
    assert "manage.py migrate" not in result.stdout


@pytest.mark.skipif(os.name != "posix", reason="Container entrypoint uses sh")
def test_migration_failure_prevents_web_start(tmp_path):
    script = Path(__file__).resolve().parents[2] / "django_startup.sh"
    result = subprocess.run(
        [
            "sh",
            "-c",
            """
        sleep() { :; }
        python3() { if [ "$2" = migrate ]; then return 1; fi; return 0; }
        entry=$1
        set -- echo web-started
        . "$entry"
        """,
            "sh",
            str(script),
        ],
        cwd=tmp_path,
        env={"TESTING": "true"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "web-started" not in result.stdout
    assert "<<< Migrated" not in result.stdout
