# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Content-lifecycle federated site sync (Phase 16, Slice 7b).

Two halves of the byte-transport, both best-effort so they never break the
promotion they hang off:

* COORDINATOR -- ``announce_promotion_to_sites``: on promotion into a subscribed
  environment, enqueue a ``content_view_sync`` federation command to each
  subscribed site carrying the coordinator's serve URL + version metadata.  The
  existing federation push worker delivers it to the site's command inbox.

* SITE -- ``handle_content_view_sync``: called from the OSS
  ``federation_actuation_service.fanout_queued_commands`` when a
  ``content_view_sync`` command surfaces; dispatches an HTTP-pull plan to the
  site's mirror host so it fetches the version's bytes and serves them locally.
  The pull result flips the received-command COMPLETE/FAILED (which the site's
  report-back worker then acks upstream).

THE BYTES ARE VERIFIED (28.4)
-----------------------------
The command is signed by the controller (federation v2 signatures), but the
bytes travel over plain LAN HTTP from a mirror host.  So every published
version carries a content manifest (``sysmanage-content.sha256``: one SHA-256
per file), and the manifest's own SHA-256, recorded on the version when it is
published, rides in the signed command as ``content_sha256``.  The site's
mirror host verifies the pulled tree against it before putting anything in
place: a changed, added or missing file, or another manifest, fails the pull
and the site keeps serving what it had.  A command with no digest (a version
published before this, or by an older engine) is refused: republish it.
"""

import json
import logging

from backend.licensing.module_loader import module_loader
from backend.persistence import db as db_module, models

logger = logging.getLogger(__name__)

CV_SYNC_COMMAND = "content_view_sync"
# The version manifest key the publish result handler fills in.
CONTENT_SHA256 = "content_sha256"


def append_content_manifest(engine, commands, store_path) -> None:
    """Publish (28.4): end the plan with the content manifest, whose SHA-256
    the result handler keeps on the version.  Engines without it add nothing
    (their versions cannot be sent to sites)."""
    if store_path and getattr(engine, "CONTENT_DIGEST_VERIFIED", False):
        commands.extend(engine.build_content_manifest_commands(store_path))


def _content_digest(cv, version, shared_db):
    """The published version's content manifest SHA-256, or None."""
    if shared_db is None:
        return None
    try:
        row = (
            shared_db.query(models.SharedContentViewVersion)
            .filter(models.SharedContentViewVersion.content_view_id == cv.id)
            .filter(models.SharedContentViewVersion.version == version)
            .first()
        )
    except Exception:  # noqa: BLE001 - announce is best-effort
        logger.warning(
            "content_lifecycle: cannot read cv %s v%s", cv.id, version, exc_info=True
        )
        return None
    manifest = row.manifest if row is not None else None
    digest = manifest.get(CONTENT_SHA256) if isinstance(manifest, dict) else None
    return digest or None


def announce_promotion_to_sites(cv, to_env, version, shared_db, tenant_db) -> None:
    """Coordinator side: announce a just-promoted CVV to every site subscribed to
    ``to_env``.  No-op off a coordinator or with no subscriptions."""
    from backend.services.server_config_service import (
        get_federation_role,
    )  # noqa: PLC0415

    if get_federation_role() != "coordinator":
        return
    subs = (
        tenant_db.query(models.EnvironmentSiteSubscription)
        .filter(models.EnvironmentSiteSubscription.environment_id == to_env.id)
        .all()
    )
    if not subs:
        return

    from backend.api.content_lifecycle import _host_fqdn  # noqa: PLC0415
    from backend.api.content_lifecycle import _resolve_cv_serving_host

    try:
        host_id = _resolve_cv_serving_host(cv, shared_db, tenant_db)[0]
        fqdn = _host_fqdn(tenant_db, host_id)
    except Exception:  # noqa: BLE001 - announce is best-effort
        logger.warning(
            "content_lifecycle: cannot resolve serve URL for cv %s; not announcing",
            cv.id,
            exc_info=True,
        )
        return
    if not fqdn:
        return
    source_url = (
        f"http://{fqdn}/content-views/{cv.id}/{to_env.name}"  # NOSONAR LAN HTTP
    )
    digest = _content_digest(cv, version, shared_db)
    if not digest:
        # Sent anyway, so the site records a clear refusal the coordinator sees
        # in the command's result rather than silently getting nothing.
        logger.warning(
            "content_lifecycle: cv %s v%s has no content manifest digest "
            "(published before 28.4?); sites will refuse it until it is "
            "republished",
            cv.id,
            version,
        )
    params = {
        "cv_id": str(cv.id),
        "cv_name": cv.name,
        "version": version,
        "env_name": to_env.name,
        "source_url": source_url,
        CONTENT_SHA256: digest,
    }

    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.services.federation_dispatch_service import (
        dispatch_command,
    )  # noqa: PLC0415

    main = sessionmaker(bind=db_module.get_engine())()
    try:
        for sub in subs:
            try:
                dispatch_command(
                    main,
                    command_type=CV_SYNC_COMMAND,
                    target_site_id=str(sub.site_id),
                    parameters=params,
                )
            except Exception:  # noqa: BLE001 - one bad site never blocks the rest
                logger.warning(
                    "content_lifecycle: announce to site %s failed",
                    sub.site_id,
                    exc_info=True,
                )
        main.commit()
    finally:
        main.close()


def handle_content_view_sync(session, cmd) -> None:
    """Site side: turn a received ``content_view_sync`` command into an HTTP-pull
    plan on the site's mirror host.  Owns the command's FSM: marks it FAILED on a
    bad payload / missing infra, else IN_PROGRESS after dispatching the pull (the
    pull result flips it COMPLETE/FAILED)."""
    from backend.services import federation_inbox_service as inbox  # noqa: PLC0415

    def _fail(reason):
        inbox.update_command_status(
            session,
            cmd.id,
            new_status=inbox.CMD_STATUS_FAILED,
            result={"error": reason},
        )

    try:
        params = json.loads(cmd.parameters_json or "{}")
    except (ValueError, TypeError):
        params = {}
    cv_id = params.get("cv_id")
    env_name = params.get("env_name")
    version = int(params.get("version") or 0)
    source_url = params.get("source_url")
    if not (cv_id and env_name and version and source_url):
        _fail("incomplete content_view_sync parameters")
        return
    digest = params.get(CONTENT_SHA256)
    if not digest:
        _fail(
            "the controller sent no content digest for this version, so its "
            "bytes cannot be verified; republish the content view on the "
            "controller and promote it again"
        )
        return

    engine = module_loader.get_module("content_lifecycle_engine")
    if engine is None:
        _fail("content_lifecycle_engine not loaded on this site")
        return
    if not getattr(engine, "CONTENT_DIGEST_VERIFIED", False):
        _fail(
            "this site's content_lifecycle_engine cannot verify pulled "
            "content; update it"
        )
        return
    settings = session.query(models.MirrorSettings).first()
    mirror = (
        session.query(models.MirrorRepository)
        .filter(models.MirrorRepository.host_id.isnot(None))
        .first()
    )
    if settings is None or mirror is None:
        _fail("site has no mirror host to receive content")
        return

    try:
        plan = engine.build_pull_content_plan(
            source_url,
            settings.mirror_root_path,
            cv_id,
            env_name,
            version,
            content_sha256=digest,
        )
    except Exception as error:  # noqa: BLE001 - the engine refuses bad input
        _fail(f"content_view_sync refused: {error}")
        return
    from backend.services.proplus_dispatch import (  # noqa: PLC0415
        enqueue_apply_plan,
        register_content_lifecycle_correlation,
    )

    msg_id = enqueue_apply_plan(host_id=str(mirror.host_id), plan=plan, timeout=7200)
    register_content_lifecycle_correlation(
        msg_id, "cv_pull", str(mirror.host_id), str(cmd.id)
    )
    inbox.update_command_status(
        session, cmd.id, new_status=inbox.CMD_STATUS_IN_PROGRESS
    )
    logger.info(
        "content_lifecycle: site pulling cv=%s env=%s v%s from %s (host %s)",
        cv_id,
        env_name,
        version,
        source_url,
        mirror.host_id,
    )
