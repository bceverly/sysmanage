# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/move_server_scope_secrets.py (ROADMAP 28.5, decided 2026-12-18):
stored secrets written to the server-wide database before the tenant-routing
fix move into a tenant's database, with their history, keeping their OpenBAO
path; dry run by default, refused with several tenants unless told, and
safe to run again."""

# pylint: disable=redefined-outer-name

import importlib.util
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select

from backend.persistence.db import Base

_SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "move_server_scope_secrets.py"
)

T1 = "11111111-1111-1111-1111-111111111111"
T2 = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(scope="module")
def mover():
    spec = importlib.util.spec_from_file_location("move_server_scope_secrets", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def dbs(tmp_path, mover):
    """A server-wide database and two tenant databases (SQLite files)."""
    engines = {}
    for name in ("server", T1, T2):
        engine = create_engine(f"sqlite:///{tmp_path / name[:8]}.db")
        Base.metadata.create_all(engine, tables=[mover.SECRETS, *mover.CHILDREN])
        engines[name] = engine
    yield engines
    for engine in engines.values():
        engine.dispose()


def _add_secret(engine, mover, name, versions=1, schedule=True):
    secret_id = uuid.uuid4()
    path = f"secret/data/secrets/api/github/{uuid.uuid4()}"
    with engine.begin() as conn:
        conn.execute(
            mover.SECRETS.insert().values(
                id=secret_id,
                name=name,
                secret_type="api_keys",
                secret_subtype="github",
                vault_token="ref-" + uuid.uuid4().hex,
                vault_path=path,
                created_at=datetime(2026, 12, 1),
                updated_at=datetime(2026, 12, 1),
                created_by="ops@example.com",
                updated_by="ops@example.com",
            )
        )
        version_table, schedule_table = mover.CHILDREN
        for number in range(1, versions + 1):
            conn.execute(
                version_table.insert().values(
                    id=uuid.uuid4(), secret_id=secret_id, version_number=number
                )
            )
        if schedule:
            conn.execute(
                schedule_table.insert().values(
                    id=uuid.uuid4(),
                    secret_id=secret_id,
                    frequency="monthly",
                    notify_days_before=7,
                    auto_rotate=False,
                    enabled=True,
                    created_at=datetime(2026, 12, 1),
                    updated_at=datetime(2026, 12, 1),
                )
            )
    return str(secret_id), path


def _count(engine, table, **where):
    query = select(func.count()).select_from(table)  # pylint: disable=not-callable
    for column, value in where.items():
        query = query.where(table.c[column] == value)
    with engine.connect() as conn:
        return conn.execute(query).scalar()


def _paths(engine, mover):
    with engine.connect() as conn:
        return {
            str(uuid.UUID(str(r.id))): r.vault_path
            for r in conn.execute(
                select(mover.SECRETS.c.id, mover.SECRETS.c.vault_path)
            )
        }


def _run(mover, dbs, tenants, **kwargs):
    lines = []
    code = mover.run(
        dbs["server"], tenants, dbs.__getitem__, out=lines.append, **kwargs
    )
    return code, "\n".join(lines)


def test_dry_run_changes_nothing(mover, dbs):
    sid, _path = _add_secret(dbs["server"], mover, "github")
    code, text = _run(mover, dbs, [T1])
    assert code == 0
    assert "Dry run" in text and f"{sid} (github) -> tenant {T1}: would move" in text
    assert _count(dbs["server"], mover.SECRETS) == 1
    assert _count(dbs[T1], mover.SECRETS) == 0


def test_one_tenant_gets_every_row_with_its_history_and_path(mover, dbs):
    first, first_path = _add_secret(dbs["server"], mover, "github", versions=3)
    second, second_path = _add_secret(dbs["server"], mover, "ssh", schedule=False)
    code, text = _run(mover, dbs, [T1], apply=True)
    assert code == 0, text
    assert _paths(dbs[T1], mover) == {first: first_path, second: second_path}
    assert _count(dbs["server"], mover.SECRETS) == 0
    versions, schedules = mover.CHILDREN
    assert _count(dbs[T1], versions, secret_id=uuid.UUID(first)) == 3
    assert _count(dbs[T1], schedules) == 1
    assert _count(dbs["server"], versions) == 0
    assert _count(dbs["server"], schedules) == 0
    assert _count(dbs[T2], mover.SECRETS) == 0


def test_the_row_is_copied_whole(mover, dbs):
    _add_secret(dbs["server"], mover, "github")
    with dbs["server"].connect() as conn:
        before = dict(conn.execute(select(mover.SECRETS)).mappings().one())
    _run(mover, dbs, [T1], apply=True)
    with dbs[T1].connect() as conn:
        after = dict(conn.execute(select(mover.SECRETS)).mappings().one())
    assert after == before


def test_running_it_again_changes_nothing(mover, dbs):
    _add_secret(dbs["server"], mover, "github", versions=2)
    assert _run(mover, dbs, [T1], apply=True)[0] == 0
    code, text = _run(mover, dbs, [T1], apply=True)
    assert code == 0
    assert "nothing to move" in text
    assert _count(dbs[T1], mover.SECRETS) == 1
    assert _count(dbs[T1], mover.CHILDREN[0]) == 2


def test_an_interrupted_run_is_finished(mover, dbs):
    """The copy landed but the server-wide row was not removed yet."""
    sid, _path = _add_secret(dbs["server"], mover, "github", versions=2)
    with dbs["server"].connect() as conn:
        row = dict(conn.execute(select(mover.SECRETS)).mappings().one())
    with dbs[T1].begin() as conn:
        conn.execute(mover.SECRETS.insert().values(**row))
    code, text = _run(mover, dbs, [T1])
    assert f"{sid} (github) -> tenant {T1}: would finish" in text
    code, text = _run(mover, dbs, [T1], apply=True)
    assert code == 0 and "finished" in text
    assert _count(dbs["server"], mover.SECRETS) == 0
    assert _count(dbs[T1], mover.SECRETS) == 1
    # the history it had not copied yet came across too
    assert _count(dbs[T1], mover.CHILDREN[0]) == 2


def test_a_different_secret_with_the_same_id_is_left_alone(mover, dbs):
    sid, path = _add_secret(dbs["server"], mover, "github")
    with dbs["server"].connect() as conn:
        row = dict(conn.execute(select(mover.SECRETS)).mappings().one())
    row["vault_path"] = "secret/data/secrets/other"
    with dbs[T1].begin() as conn:
        conn.execute(mover.SECRETS.insert().values(**row))
    code, text = _run(mover, dbs, [T1], apply=True)
    assert code == 1
    assert f"{sid} (github) -> tenant {T1}: conflict" in text
    assert _paths(dbs["server"], mover) == {sid: path}
    assert _paths(dbs[T1], mover) == {sid: "secret/data/secrets/other"}


def test_two_tenants_are_refused_without_instructions(mover, dbs):
    sid, _path = _add_secret(dbs["server"], mover, "github")
    code, text = _run(mover, dbs, [T1, T2], apply=True)
    assert code == 2
    assert "Refused, nothing changed" in text and f"--assign {sid}=TENANT_ID" in text
    assert _count(dbs["server"], mover.SECRETS) == 1
    assert _count(dbs[T1], mover.SECRETS) == _count(dbs[T2], mover.SECRETS) == 0


def test_two_tenants_with_a_tenant_per_secret(mover, dbs):
    first, _p1 = _add_secret(dbs["server"], mover, "github")
    second, _p2 = _add_secret(dbs["server"], mover, "ssh")
    third, third_path = _add_secret(dbs["server"], mover, "kept")
    assignments = mover.parse_assignments([f"{first}={T1}", f"{second.upper()}={T2}"])
    code, text = _run(
        mover, dbs, [T1, T2], assignments=assignments, leave=[third], apply=True
    )
    assert code == 0, text
    assert set(_paths(dbs[T1], mover)) == {first}
    assert set(_paths(dbs[T2], mover)) == {second}
    assert _paths(dbs["server"], mover) == {third: third_path}
    assert f"{third} (kept): left at server scope" in text


@pytest.mark.parametrize(
    "assign,leave,expected",
    [
        (["{sid}=" + "33333333-3333-3333-3333-333333333333"], [], "no database"),
        ([f"{uuid.UUID(int=5)}={T1}"], [], "not here"),
        (["{sid}=" + T1], ["{sid}"], "both assigned and left"),
    ],
)
def test_bad_instructions_are_refused(mover, dbs, assign, leave, expected):
    sid, _path = _add_secret(dbs["server"], mover, "github")
    assignments = mover.parse_assignments([a.format(sid=sid) for a in assign])
    code, text = _run(
        mover,
        dbs,
        [T1, T2],
        assignments=assignments,
        leave=[x.format(sid=sid) for x in leave],
        apply=True,
    )
    assert code == 2 and expected in text
    assert _count(dbs["server"], mover.SECRETS) == 1


@pytest.mark.parametrize("value", ["no-equals", "abc=" + T1, f"{T1}=", f"{T1}=xyz"])
def test_malformed_assign_is_refused(mover, value):
    with pytest.raises(mover.MoveRefused):
        mover.parse_assignments([value])


def test_no_tenant_database_is_refused(mover, dbs):
    _add_secret(dbs["server"], mover, "github")
    code, text = _run(mover, dbs, [], apply=True)
    assert code == 2 and "no tenant database" in text
    assert _count(dbs["server"], mover.SECRETS) == 1


def test_a_tenant_on_the_server_wide_database_is_skipped(mover, dbs):
    _add_secret(dbs["server"], mover, "github")
    lines = []
    code = mover.run(
        dbs["server"], [T1], lambda _t: dbs["server"], apply=True, out=lines.append
    )
    assert code == 0
    assert "uses the server-wide database; left" in "\n".join(lines)
    assert _count(dbs["server"], mover.SECRETS) == 1


def test_main_dry_run_and_apply(mover, dbs, capsys):
    _add_secret(dbs["server"], mover, "github")

    def wiring():
        return dbs["server"], [T1], dbs.__getitem__

    assert mover.main([], wiring=wiring) == 0
    assert "Dry run" in capsys.readouterr().out
    assert _count(dbs[T1], mover.SECRETS) == 0
    assert mover.main(["--apply"], wiring=wiring) == 0
    assert _count(dbs[T1], mover.SECRETS) == 1


def test_main_with_multitenancy_off_does_nothing(mover, capsys):
    assert mover.main(["--apply"], wiring=lambda: None) == 0
    assert "Multi-tenancy is off" in capsys.readouterr().out


def test_main_refuses_a_malformed_assign(mover, capsys):
    assert mover.main(["--assign", "nope"], wiring=lambda: pytest.fail("wired")) == 2
    assert "Refused" in capsys.readouterr().out
