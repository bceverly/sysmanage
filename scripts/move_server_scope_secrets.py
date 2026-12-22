#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
move-server-scope-secrets -- move stored secrets written before the
tenant-routing fix into a tenant's database (one-off, multi-tenant servers).

Before the fix, /api/v1/stored-secrets read and wrote the server-wide
(bootstrap) database, so on a multi-tenant server every stored secret
created until then sits there with no tenant recorded.  The routes now use
the active tenant's database, so those rows are only reachable with no
tenant selected.  This script moves them (with their version history and
rotation schedules) into a tenant's database.

The secret content stays where it is in OpenBAO: a row holds the absolute
OpenBAO path, which the server reads with its own token whatever tenant is
active, so a moved row keeps working without touching OpenBAO.

  * Exactly one tenant: every row goes to it.
  * More than one tenant: refused unless every row is given its tenant with
    --assign SECRET_ID=TENANT_ID (or left at server scope with --leave).
  * Dry run unless --apply.  Idempotent: a row already copied is not copied
    again, and an interrupted run is finished by running it again.

Usage:
  move-server-scope-secrets                     # dry run: what would move
  move-server-scope-secrets --apply             # move (one tenant)
  move-server-scope-secrets --assign ID=TENANT --assign ID2=TENANT2 --apply

Run it on the server, after the upgrade, with OpenBAO running (tenant
databases are reached with leased credentials).
"""

import argparse
import sys
import uuid
from pathlib import Path

from sqlalchemy import inspect, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# pylint: disable=wrong-import-position
from backend.persistence.models.proplus import (  # noqa: E402
    RotationSchedule,
    SecretVersion,
)
from backend.persistence.models.secret import Secret  # noqa: E402

# pylint: enable=wrong-import-position

SECRETS = Secret.__table__
# Rows that belong to a secret and move with it (they reference secrets.id).
CHILDREN = (SecretVersion.__table__, RotationSchedule.__table__)


class MoveRefused(Exception):
    """The move cannot go ahead as asked; nothing was changed."""


def _uuid(value, what):
    try:
        return str(uuid.UUID(str(value).strip()))
    except ValueError as error:
        raise MoveRefused(f"{what} is not a UUID: {value!r}") from error


def parse_assignments(values):
    """``["SECRET_ID=TENANT_ID", ...]`` -> {secret_id: tenant_id}."""
    assignments = {}
    for value in values or []:
        secret_id, sep, tenant_id = value.partition("=")
        if not sep or not tenant_id.strip():
            raise MoveRefused(f"--assign wants SECRET_ID=TENANT_ID, got {value!r}")
        assignments[_uuid(secret_id, "secret id")] = _uuid(tenant_id, "tenant id")
    return assignments


def source_secrets(engine):
    """(id, name) of every stored secret in the server-wide database."""
    if not inspect(engine).has_table(SECRETS.name):
        return []
    with engine.connect() as conn:
        rows = conn.execute(
            select(SECRETS.c.id, SECRETS.c.name).order_by(SECRETS.c.name)
        ).all()
    return [(str(uuid.UUID(str(row.id))), row.name) for row in rows]


def plan(secret_ids, tenant_ids, assignments, leave):
    """{secret_id: tenant_id} for every row to move.  Raises MoveRefused,
    naming every problem, when the instructions do not cover the rows."""
    tenants = set(tenant_ids)
    known = set(secret_ids)
    if not tenants and known - set(leave):
        raise MoveRefused(
            "there is no tenant database to move secrets into (or the tenant "
            "registry could not be read: see the log)"
        )
    problems = [
        f"--assign/--leave names a secret that is not here: {sid}"
        for sid in sorted((set(assignments) | set(leave)) - known)
    ]
    problems += [
        f"--assign names a tenant with no database: {tid}"
        for tid in sorted(set(assignments.values()) - tenants)
    ]
    problems += [
        f"secret {sid} is both assigned and left"
        for sid in sorted(set(assignments) & set(leave))
    ]
    moves = {}
    for sid in secret_ids:
        if sid in leave:
            continue
        if sid in assignments:
            moves[sid] = assignments[sid]
        elif len(tenants) == 1:
            moves[sid] = next(iter(tenants))
        else:
            problems.append(
                f"secret {sid} has no tenant: give it --assign {sid}=TENANT_ID "
                "or --leave it"
            )
    if problems:
        raise MoveRefused("\n".join(problems))
    return moves


def _same_database(first, second):
    """True when two engines reach the same database (credentials aside)."""
    a, b = first.url, second.url
    return (a.drivername, a.host, a.port, a.database) == (
        b.drivername,
        b.host,
        b.port,
        b.database,
    )


def _child_tables(engine):
    names = set(inspect(engine).get_table_names())
    return [table for table in CHILDREN if table.name in names]


def _copy_missing(conn_from, conn_to, table, where):
    """Insert the rows of ``table`` matching ``where`` that the target lacks
    (by primary key); returns how many were copied."""
    rows = conn_from.execute(select(table).where(where(table))).mappings().all()
    copied = 0
    for row in rows:
        exists = conn_to.execute(
            select(table.c.id).where(table.c.id == row["id"])
        ).first()
        if exists is None:
            conn_to.execute(table.insert().values(**dict(row)))
            copied += 1
    return copied


def move_one(source, target, secret_id, apply):
    """Move one secret.  Returns one of: ``moved``, ``finished`` (an earlier
    run copied it; the server-wide row is now removed), ``would move``,
    ``would finish``, ``gone`` (already moved) or ``conflict`` (the tenant
    has a different secret with this id: left alone)."""
    key = uuid.UUID(secret_id)
    with source.connect() as conn:
        row = (
            conn.execute(select(SECRETS).where(SECRETS.c.id == key)).mappings().first()
        )
    if row is None:
        return "gone"
    with target.connect() as conn:
        present = conn.execute(
            select(SECRETS.c.vault_path).where(SECRETS.c.id == key)
        ).first()
    if present is not None and present.vault_path != row["vault_path"]:
        return "conflict"
    if not apply:
        return "would finish" if present is not None else "would move"
    children = [t for t in _child_tables(source) if t in _child_tables(target)]
    with source.connect() as conn_from, target.begin() as conn_to:
        if present is None:
            conn_to.execute(SECRETS.insert().values(**dict(row)))
        for table in children:
            _copy_missing(conn_from, conn_to, table, lambda t: t.c.secret_id == key)
    with source.begin() as conn:
        for table in _child_tables(source):
            conn.execute(table.delete().where(table.c.secret_id == key))
        conn.execute(SECRETS.delete().where(SECRETS.c.id == key))
    return "finished" if present is not None else "moved"


def run(
    source,
    tenant_ids,
    engine_for,
    *,
    assignments=None,
    leave=(),
    apply=False,
    out=print,
):
    """Plan and (with ``apply``) carry out the move.  ``engine_for(tenant_id)``
    returns a tenant's engine.  Returns the exit code."""
    secrets = source_secrets(source)
    if not secrets:
        out("No stored secrets in the server-wide database: nothing to move.")
        return 0
    names = dict(secrets)
    try:
        moves = plan(
            [sid for sid, _name in secrets],
            [str(t) for t in tenant_ids],
            assignments or {},
            {_uuid(s, "secret id") for s in leave},
        )
    except MoveRefused as error:
        out(f"Refused, nothing changed:\n{error}")
        return 2
    engines = {}
    failures = 0
    out("Dry run, nothing changed (add --apply to move):" if not apply else "Moving:")
    for sid, tenant_id in moves.items():
        if tenant_id not in engines:
            engines[tenant_id] = engine_for(tenant_id)
        target = engines[tenant_id]
        if _same_database(source, target):
            out(
                # codeql[py/clear-text-logging-sensitive-data] a secret's id and display name for the operator's plan, never its value
                f"  {sid} ({names[sid]}): tenant {tenant_id} uses the server-wide database; left"
            )
            continue
        status = move_one(source, target, sid, apply)
        failures += status == "conflict"
        # codeql[py/clear-text-logging-sensitive-data] a secret's id and display name for the operator's plan, never its value
        out(f"  {sid} ({names[sid]}) -> tenant {tenant_id}: {status}")
    for sid in sorted(set(names) - set(moves)):
        # codeql[py/clear-text-logging-sensitive-data] a secret's id and display name for the operator's plan, never its value
        out(f"  {sid} ({names[sid]}): left at server scope")
    if failures:
        out(
            "A tenant already holds a different secret with the same id: those rows were left."
        )
    return 1 if failures else 0


def _server_wiring():  # pragma: no cover - needs a configured server
    """(source engine, tenant ids, engine_for) on this server, or None when
    multi-tenancy is off (one database: nothing to move)."""
    # pylint: disable=import-outside-toplevel
    from backend.config import config
    from backend.persistence import db as db_module
    from backend.persistence.partitions import (
        PARTITION_TENANT,
        provisioned_tenant_ids,
        resolve_engine,
    )

    if not config.is_multitenancy_enabled():
        return None
    return (
        db_module.get_engine(),
        provisioned_tenant_ids(),
        lambda tenant_id: resolve_engine(
            partition=PARTITION_TENANT, tenant_id=tenant_id
        ),
    )


def main(argv=None, wiring=None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--apply", action="store_true", help="Move (default: dry run).")
    parser.add_argument(
        "--assign",
        action="append",
        metavar="SECRET_ID=TENANT_ID",
        help="The tenant one secret goes to (needed with more than one tenant).",
    )
    parser.add_argument(
        "--leave",
        action="append",
        metavar="SECRET_ID",
        default=[],
        help="Leave this secret at server scope.",
    )
    args = parser.parse_args(argv)
    try:
        assignments = parse_assignments(args.assign)
    except MoveRefused as error:
        print(f"Refused, nothing changed:\n{error}")
        return 2
    wired = (wiring or _server_wiring)()
    if wired is None:
        print("Multi-tenancy is off: there is one database, nothing to move.")
        return 0
    source, tenant_ids, engine_for = wired
    return run(
        source,
        tenant_ids,
        engine_for,
        assignments=assignments,
        leave=args.leave,
        apply=args.apply,
    )


if __name__ == "__main__":
    sys.exit(main())
