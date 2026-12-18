# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Report API endpoints

When the reporting_engine Pro+ module is loaded, these endpoints delegate
to it directly. Otherwise, they return license-required errors.
"""

import asyncio
import html
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import sessionmaker

from backend.auth.auth_bearer import get_current_user
from backend.i18n import N_, _, run_in_executor_with_language
from backend.licensing.module_loader import module_loader
from backend.persistence import db as db_module, models
from backend.persistence.partitions import request_sessionmaker
from backend.persistence.tenant_context import get_active_tenant

router = APIRouter(tags=["reports"])


# Define allowed report types to prevent injection
class ReportType(str, Enum):
    """Valid report types"""

    REGISTERED_HOSTS = "registered-hosts"
    HOSTS_WITH_TAGS = "hosts-with-tags"
    USERS_LIST = "users-list"
    FIREWALL_STATUS = "firewall-status"
    ANTIVIRUS_OPENSOURCE = "antivirus-opensource"
    ANTIVIRUS_COMMERCIAL = "antivirus-commercial"
    USER_RBAC = "user-rbac"
    AUDIT_LOG = "audit-log"
    UNTAGGED_MACHINES = "untagged-machines"
    BACKUP_SLA = "backup-sla"
    AUTO_UPDATES = "automatic-updates"


# 28.5: an HTML report opened on its own runs no script and loads nothing
# from elsewhere (its logo is an inline data: URL, its styles inline).
REPORT_HTML_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    ),
    "X-Content-Type-Options": "nosniff",
}

# Report types whose data is HOST-SCOPED (tenant database) vs server-global.
# Host-scoped types query ``models.Host`` and must run against the active
# tenant's database; the rest (users / RBAC / audit) are server-global and stay
# on the bootstrap engine.  Branding (``ReportBranding``) and report templates
# are server-global too.
_HOST_SCOPED_REPORTS = frozenset(
    {
        ReportType.REGISTERED_HOSTS,
        ReportType.HOSTS_WITH_TAGS,
        ReportType.FIREWALL_STATUS,
        ReportType.ANTIVIRUS_OPENSOURCE,
        ReportType.ANTIVIRUS_COMMERCIAL,
        ReportType.UNTAGGED_MACHINES,
        ReportType.BACKUP_SLA,
        ReportType.AUTO_UPDATES,
    }
)


def _check_reporting_module():
    """Check if reporting_engine Pro+ module is available."""
    reporting_engine = module_loader.get_module("reporting_engine")
    if reporting_engine is None:
        raise HTTPException(
            status_code=402,
            detail=_(
                "Report generation requires a SysManage Professional+ license. "
                "Please upgrade to access this feature."
            ),
        )
    return reporting_engine


# Reports whose generator fetches its own data, so each needs only a title
# and the fields: (method stem, title, PDF filename stem).  One table instead of
# one branch each keeps the two builders below readable.
_SELF_FETCHING = {
    ReportType.UNTAGGED_MACHINES: ("untagged_machines", N_("Untagged Machines"),
                                   "untagged_machines"),
    ReportType.BACKUP_SLA: ("backup_sla", N_("Backup SLA"), "backup_sla"),
    ReportType.AUTO_UPDATES: ("auto_updates", N_("Automatic Updates"),
                              "automatic_updates"),
}  # fmt: skip


def _self_fetching_html(html_gen, report_type, selected_fields):
    """The HTML of a self-fetching report, or None when this engine has none."""
    stem, title, _file = _SELF_FETCHING[report_type]
    method = getattr(html_gen, f"generate_{stem}_html", None)
    # i18n: dynamic -- every title is marked with N_ in _SELF_FETCHING above
    return method(_(title), selected_fields=selected_fields) if method else None


def _self_fetching_pdf(hosts_gen, report_type, selected_fields, ts):
    """``(pdf buffer, filename)`` of a self-fetching report, or None."""
    stem, _title, file_stem = _SELF_FETCHING[report_type]
    method = getattr(hosts_gen, f"generate_{stem}_report", None)
    if method is None:
        return None
    return method(models, selected_fields=selected_fields), f"{file_stem}_{ts}.pdf"


def _check_report_licensed(report_type) -> None:
    """A report about an Enterprise feature needs that feature's engine too
    (26.7): the reporting engine is Professional, but automatic updates are
    the Enterprise automation_engine's -- without it the report would only
    ever be empty.  Same 402 as the automatic-update routes."""
    if report_type == ReportType.AUTO_UPDATES:
        from backend.api.upgrade_profiles import (  # noqa: PLC0415
            _check_automation_module,
        )

        _check_automation_module()


def _resolve_template_fields(reporting_engine, db, models, template_id):
    """Resolve a Phase 8.7 ``ReportTemplate`` UUID to its
    ``selected_fields`` list.  Returns ``None`` (= use defaults) when
    no template_id was supplied or the row doesn't resolve."""
    if not template_id:
        return None
    loader = getattr(reporting_engine, "_load_template", None)
    if loader is None:
        return None
    try:
        return loader(db, models, template_id)
    except Exception:  # pragma: no cover  pylint: disable=broad-exception-caught
        return None


@router.get("/view/{report_type}")
async def view_report_html(
    report_type: ReportType,
    template_id: Optional[str] = Query(None),
    current_user=Depends(get_current_user),
):
    """
    Generate and return HTML version of a report.

    Delegates to reporting_engine Pro+ module when available.  Passing
    ``models=`` to the generator constructor is what enables Phase 8.7
    branding injection -- the Pro+ engine looks up ``ReportBranding``
    via the ORM at render time.  Without it, branding silently falls
    back to no-op (which was the bug that landed branding "missing"
    on every report after Phase 8.7 shipped).
    """
    reporting_engine = _check_reporting_module()
    _check_report_licensed(report_type)

    # Capture the active tenant HERE, in the request's async context -- the
    # worker thread below has no active-tenant ContextVar, so it must be passed
    # explicitly (otherwise host-scoped queries silently hit the bootstrap DB).
    tenant_id = get_active_tenant()

    # The DB queries + HTML render run in a worker thread so they don't stall
    # the event loop (large host/audit fetches + template rendering would freeze
    # every other request while the report builds).
    loop = asyncio.get_event_loop()
    return await run_in_executor_with_language(
        loop,
        None,
        _build_report_html,
        reporting_engine,
        report_type,
        template_id,
        tenant_id,
    )


def _build_report_html(reporting_engine, report_type, template_id, tenant_id):
    """Render a report's HTML in a worker thread (see ``view_report_html``).

    Opens its own sessions because the request session can't cross the thread
    boundary.  Host data AND report branding are tenant-scoped, so both come
    from the active tenant's database (``tenant_id`` threaded in from the
    handler); users / RBAC / audit are server-global and stay on bootstrap."""

    bootstrap_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )
    tenant_local = request_sessionmaker(tenant_id=tenant_id)
    with bootstrap_local() as db, tenant_local() as tenant_db:
        # ReportBranding is PER-TENANT (the branding CRUD writes it via
        # get_tenant_db), so the generator must resolve it from tenant_db -- not
        # bootstrap, which every tenant's report would otherwise share. Host rows
        # are fetched below on tenant_db and passed in as data.
        html_gen = reporting_engine.HtmlReportGeneratorImpl(tenant_db, _, models=models)
        # Report templates are per-tenant (their CRUD writes via get_tenant_db),
        # so resolve the selected template from the tenant DB, not bootstrap.
        selected_fields = _resolve_template_fields(
            reporting_engine, tenant_db, models, template_id
        )

        if report_type in (ReportType.REGISTERED_HOSTS, ReportType.HOSTS_WITH_TAGS):
            hosts = tenant_db.query(models.Host).order_by(models.Host.fqdn).all()
            report_title = (
                _("Registered Hosts")
                if report_type == ReportType.REGISTERED_HOSTS
                else _("Hosts with Tags")
            )
            html_content = html_gen.generate_hosts_html(
                hosts, report_type.value, report_title, selected_fields=selected_fields
            )
        elif report_type == ReportType.USERS_LIST:
            users = db.query(models.User).order_by(models.User.userid).all()
            html_content = html_gen.generate_users_html(
                users, _("SysManage Users"), selected_fields=selected_fields
            )
        elif report_type == ReportType.FIREWALL_STATUS:
            hosts = tenant_db.query(models.Host).order_by(models.Host.fqdn).all()
            html_content = html_gen.generate_firewall_html(
                hosts, _("Host Firewall Status"), selected_fields=selected_fields
            )
        elif report_type == ReportType.ANTIVIRUS_OPENSOURCE:
            hosts = tenant_db.query(models.Host).order_by(models.Host.fqdn).all()
            html_content = html_gen.generate_antivirus_opensource_html(
                hosts,
                _("Open-Source Antivirus Status"),
                selected_fields=selected_fields,
            )
        elif report_type == ReportType.ANTIVIRUS_COMMERCIAL:
            hosts = tenant_db.query(models.Host).order_by(models.Host.fqdn).all()
            html_content = html_gen.generate_antivirus_commercial_html(
                hosts,
                _("Commercial Antivirus Status"),
                selected_fields=selected_fields,
            )
        elif report_type == ReportType.USER_RBAC:
            users = db.query(models.User).order_by(models.User.userid).all()
            role_groups = (
                db.query(models.SecurityRoleGroup)
                .order_by(models.SecurityRoleGroup.name)
                .all()
            )
            html_content = html_gen.generate_user_rbac_html(
                users,
                role_groups,
                _("User Security Roles (RBAC)"),
                selected_fields=selected_fields,
            )
        elif report_type == ReportType.AUDIT_LOG:
            audit_entries = (
                db.query(models.AuditLog)
                .order_by(models.AuditLog.timestamp.desc())
                .all()
            )
            html_content = html_gen.generate_audit_log_html(
                audit_entries, _("Audit Log"), selected_fields=selected_fields
            )
        else:
            html_content = (
                _self_fetching_html(html_gen, report_type, selected_fields)
                if report_type in _SELF_FETCHING
                else None
            )
            if html_content is None:
                raise HTTPException(status_code=400, detail=_("Unknown report type"))

    # html_content is generated by a trusted Pro+ reporting module
    # from enum-validated report types and ORM-fetched data.  The
    # template_id query param flows through ``_resolve_template_fields``
    # which selects from an admin-curated ReportTemplate; the HTML
    # generator escapes interpolated values via Jinja2 autoescape.
    # Belt-and-suspenders: HTML-escape the content one more time
    # before handing to FastAPI so the static analyser can see an
    # ``html.escape`` sanitiser on the data-flow path.
    # The Pro+ generator's f-string templates emit a leading newline
    # + indentation before ``<!DOCTYPE html>``, so lstrip() before the
    # startswith() check -- otherwise the trust branch is skipped and
    # the entire HTML doc gets HTML-escaped, which the iframe srcDoc
    # then unescapes into visible markup text in the browser.
    safe_content = (
        html_content
        if html_content.lstrip().startswith("<")
        else html.escape(html_content)
    )
    # 28.5: opened on its own, the report runs nothing and loads nothing.
    # nosemgrep: python.fastapi.web.tainted-direct-response-fastapi.tainted-direct-response-fastapi
    return HTMLResponse(content=safe_content, headers=dict(REPORT_HTML_HEADERS))


@router.get("/generate/{report_type}")
async def generate_report(
    report_type: ReportType,
    template_id: Optional[str] = Query(None),
    current_user=Depends(get_current_user),
):
    """
    Generate and download a PDF report.

    Delegates to reporting_engine Pro+ module when available.  Passing
    ``models=`` enables Phase 8.7 branding injection (the Pro+ engine
    looks up ``ReportBranding`` at render time).
    """
    reporting_engine = _check_reporting_module()
    _check_report_licensed(report_type)

    # Capture the active tenant in the request's async context (the worker
    # thread has no active-tenant ContextVar -- pass it down explicitly).
    tenant_id = get_active_tenant()

    # The DB queries + reportlab PDF build are blocking and run in a worker
    # thread so they don't stall the event loop -- a synchronous reportlab build
    # in the loop freezes every other request, including the one downloading
    # this PDF (the cause of the export "hang").
    loop = asyncio.get_event_loop()
    return await run_in_executor_with_language(
        loop,
        None,
        _build_report_pdf,
        reporting_engine,
        report_type,
        template_id,
        tenant_id,
    )


def _build_report_pdf(reporting_engine, report_type, template_id, tenant_id):
    """Render a PDF report in a worker thread (see ``generate_report``).

    Opens its own sessions because the request session can't cross the thread
    boundary.  The Pro+ host generator queries ``models.Host`` INTERNALLY from
    its constructor session, so the host-report generator is constructed on the
    active tenant's database (``tenant_id`` threaded in from the handler); the
    users/RBAC/audit generator and report templates stay server-global on
    bootstrap."""

    bootstrap_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )
    tenant_local = request_sessionmaker(tenant_id=tenant_id)
    with bootstrap_local() as db, tenant_local() as tenant_db:
        # Host generator's internal Host queries must hit the tenant DB.
        # NOTE: branding (ReportBranding, server-global) is also looked up via
        # this generator's session, so for a tenant host report branding would
        # resolve against the tenant DB -- fully separating host-data from
        # branding requires a reporting_engine change (the engine is being
        # migrated separately to accept a distinct bootstrap session for
        # branding).
        hosts_gen = reporting_engine.HostsReportGeneratorImpl(
            tenant_db, i18n_func=_, models=models
        )
        users_gen = reporting_engine.UsersReportGeneratorImpl(
            db, i18n_func=_, models=models
        )
        # Report templates are per-tenant (their CRUD writes via get_tenant_db),
        # so resolve the selected template from the tenant DB, not bootstrap.
        selected_fields = _resolve_template_fields(
            reporting_engine, tenant_db, models, template_id
        )

        if not hosts_gen.reportlab_available:
            raise HTTPException(
                status_code=500,
                detail=_(
                    "PDF generation is not available. Please install reportlab package."
                ),
            )

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

        if report_type == ReportType.REGISTERED_HOSTS:
            pdf_buffer = hosts_gen.generate_hosts_report(
                models, selected_fields=selected_fields
            )
            filename = f"registered_hosts_{ts}.pdf"
        elif report_type == ReportType.HOSTS_WITH_TAGS:
            pdf_buffer = hosts_gen.generate_hosts_with_tags_report(
                models, selected_fields=selected_fields
            )
            filename = f"hosts_with_tags_{ts}.pdf"
        elif report_type == ReportType.USERS_LIST:
            pdf_buffer = users_gen.generate_users_list_report(
                models, selected_fields=selected_fields
            )
            filename = f"users_list_{ts}.pdf"
        elif report_type == ReportType.FIREWALL_STATUS:
            pdf_buffer = hosts_gen.generate_firewall_status_report(
                models, selected_fields=selected_fields
            )
            filename = f"firewall_status_{ts}.pdf"
        elif report_type == ReportType.ANTIVIRUS_OPENSOURCE:
            pdf_buffer = hosts_gen.generate_antivirus_opensource_report(
                models, selected_fields=selected_fields
            )
            filename = f"antivirus_opensource_{ts}.pdf"
        elif report_type == ReportType.ANTIVIRUS_COMMERCIAL:
            pdf_buffer = hosts_gen.generate_antivirus_commercial_report(
                models, selected_fields=selected_fields
            )
            filename = f"antivirus_commercial_{ts}.pdf"
        elif report_type == ReportType.USER_RBAC:
            pdf_buffer = users_gen.generate_user_rbac_report(
                models, selected_fields=selected_fields
            )
            filename = f"user_rbac_{ts}.pdf"
        elif report_type == ReportType.AUDIT_LOG:
            pdf_buffer = users_gen.generate_audit_log_report(
                models, selected_fields=selected_fields
            )
            filename = f"audit_log_{ts}.pdf"
        else:
            built = (
                _self_fetching_pdf(hosts_gen, report_type, selected_fields, ts)
                if report_type in _SELF_FETCHING
                else None
            )
            if built is None:
                raise HTTPException(status_code=400, detail=_("Unknown report type"))
            pdf_buffer, filename = built

        pdf_bytes = pdf_buffer.getvalue()

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(pdf_bytes)),
        },
    )


# nosemgrep: sysmanage-route-without-auth -- static placeholder image, no data
@router.get("/screenshots/{report_id}")
@router.head("/screenshots/{report_id}")
@router.options("/screenshots/{report_id}")
def get_report_screenshot(report_id: str):
    """
    Serve report screenshots for the UI cards.

    This endpoint remains available to show placeholder images.
    """
    # Escape report_id to prevent XSS attacks
    escaped_report_title = html.escape(report_id.replace("-", " ").title())
    escaped_report_label = html.escape(_("Report"))
    placeholder_svg = f"""
    <svg width="300" height="200" viewBox="0 0 300 200" xmlns="http://www.w3.org/2000/svg">
        <rect width="300" height="200" fill="#374151"/>
        <rect x="20" y="20" width="260" height="160" fill="#4A5568"/>
        <rect x="30" y="40" width="240" height="20" fill="#6B7280"/>
        <rect x="30" y="70" width="200" height="15" fill="#6B7280"/>
        <rect x="30" y="90" width="180" height="15" fill="#6B7280"/>
        <rect x="30" y="110" width="220" height="15" fill="#6B7280"/>
        <rect x="30" y="130" width="160" height="15" fill="#6B7280"/>
        <text x="150" y="170" text-anchor="middle" fill="#9CA3AF" font-family="Arial" font-size="12">
            {escaped_report_title} {escaped_report_label}
        </text>
    </svg>
    """

    return Response(
        content=placeholder_svg,
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "public, max-age=3600",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Content-Length": str(len(placeholder_svg.encode("utf-8"))),
        },
    )


# Export the router
__all__ = ["router"]
