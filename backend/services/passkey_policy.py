# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Passkey policy: what a sign-in must use.

Two admin policies, both kept on the ``mfa_settings`` row beside today's
MFA requirement:

* **Phishing-resistant MFA** (``phishing_resistant_scope``): "off",
  "admins" or "everyone".  A user in scope who has a passkey must use it as
  the second factor; the authenticator app and emailed codes, which a fake
  sign-in page can relay, are refused, and backup codes are the only
  fallback (each use audited and emailed to the user and the
  administrators: ``passkey_backup_codes.note_use``).  Emailed codes are
  never offered to a user in scope, passkey or not.  A user in scope with no passkey is refused at sign-in once the
  grace period has passed, counted from when the policy was switched on or
  from the account's creation, whichever is later -- the same rule as the
  MFA requirement.
* **Passwordless sign-in** (``passwordless_policy``): "allowed" (each user
  opts in from the Profile page), "required" (on for every user, who cannot
  turn it off) or "forbidden".  In multi-tenant mode a tenant's own setting
  overrides the server's for that tenant's users; a user with access to
  several tenants gets the strictest answer (forbidden, then required).

Single sign-on users are not affected: they sign in at their identity
provider, whose own MFA applies.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Set

from sqlalchemy.orm import Session

from backend.config import config
from backend.persistence.models import UserPasskeyPreference
from backend.services import mfa_service, passkey_service

SCOPE_OFF = "off"
SCOPE_ADMINS = "admins"
SCOPE_EVERYONE = "everyone"
SCOPES = (SCOPE_OFF, SCOPE_ADMINS, SCOPE_EVERYONE)

POLICY_ALLOWED = "allowed"
POLICY_REQUIRED = "required"
POLICY_FORBIDDEN = "forbidden"
POLICIES = (POLICY_ALLOWED, POLICY_REQUIRED, POLICY_FORBIDDEN)

# The tenant setting (registry_tenant.settings) holding the tenant override.
# Named without "password" on purpose: CodeQL treats a name like that as a
# password and flags every log line the setting name reaches.
TENANT_POLICY_SETTING = "passwordless_policy"

# Second-factor methods, in the order the sign-in page offers them.
METHOD_PASSKEY = "passkey"
CODE_METHODS = ("totp", "backup_code", "email_otp")

# Refusal reason codes (machine-readable, never translated).
REFUSE_PASSKEY_REQUIRED = "passkey_required"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is None:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


# ---------------------------------------------------------------------
# Phishing-resistant MFA
# ---------------------------------------------------------------------


def in_scope(settings, user) -> bool:
    """Whether the phishing-resistant requirement covers ``user``."""
    scope = (getattr(settings, "phishing_resistant_scope", None) or SCOPE_OFF).lower()
    if scope == SCOPE_EVERYONE:
        return True
    return scope == SCOPE_ADMINS and bool(getattr(user, "is_admin", False))


def deadline(settings, user, grace_from=None) -> Optional[datetime]:
    """When ``user`` must have a passkey by (None when not in scope).

    The grace period runs from the latest of: the account's creation, the
    requirement being switched on (or widened), and ``grace_from`` (an
    administrator's reset of the user's factors; see ``user_deadline``).
    """
    if not in_scope(settings, user):
        return None
    created = _naive(getattr(user, "created_at", None))
    since = _naive(getattr(settings, "phishing_resistant_since", None))
    starts = [
        moment for moment in (created, since, _naive(grace_from)) if moment is not None
    ]
    start = max(starts) if starts else _now()
    grace = getattr(settings, "phishing_resistant_grace_days", None)
    return start + timedelta(days=14 if grace is None else int(grace))


def _preference_row(db: Session, user_id):
    return (
        db.query(UserPasskeyPreference)
        .filter(UserPasskeyPreference.user_id == user_id)
        .first()
    )


def user_deadline(db: Session, settings, user) -> Optional[datetime]:
    """``deadline`` with the user's own grace restart taken into account."""
    row = _preference_row(db, user.id)
    return deadline(settings, user, getattr(row, "grace_from", None))


def overdue(db: Session, settings, user, now: Optional[datetime] = None) -> bool:
    """In scope and the grace period is over (the caller checks passkeys)."""
    due = user_deadline(db, settings, user)
    return due is not None and (now or _now()) > due


def code_methods_allowed(db: Session, settings, user) -> Set[str]:
    """The code methods the sign-in's code step accepts for ``user``.

    In scope with a passkey: backup codes only (the recovery path).  In
    scope without one yet (the grace period): the authenticator app and
    backup codes, never an emailed code.
    """
    if not in_scope(settings, user):
        return set(CODE_METHODS)
    if passkey_service.has_passkey(db, user.id):
        return {"backup_code"}
    return {"totp", "backup_code"}


# ---------------------------------------------------------------------
# Passwordless
# ---------------------------------------------------------------------


def _clean(policy) -> Optional[str]:
    value = str(policy or "").lower()
    return value if value in POLICIES else None


def tenant_policy(tenant_id) -> Optional[str]:
    """A tenant's own passwordless policy, or None when it has none."""
    from backend.config import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        settings_service,
    )

    return _clean(
        settings_service.get_tenant_setting(str(tenant_id), TENANT_POLICY_SETTING)
    )


def _user_tenant_ids(userid: str) -> List[str]:
    """The tenants ``userid`` has live grants to (multi-tenant mode only)."""
    if not config.is_multitenancy_enabled():
        return []
    try:
        from backend.persistence.partitions import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
            PARTITION_REGISTRY,
            get_sessionmaker,
        )
        from backend.services import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
            registry_service,
        )

        session = get_sessionmaker(partition=PARTITION_REGISTRY)()
        try:
            registry_user_id = registry_service.resolve_registry_user_id(
                session, userid
            )
            if registry_user_id is None:
                return []
            return [
                str(grant.tenant_id)
                for grant in registry_service.list_user_grants(
                    session, registry_user_id
                )
            ]
        finally:
            session.close()
    except Exception:  # pylint: disable=broad-exception-caught
        return []


def policy_for_user(settings, userid: str) -> str:
    """The passwordless policy that applies to ``userid``.

    Each of the user's tenants contributes its own policy (or the server's
    when it has none); the strictest wins: forbidden, then required.
    """
    server = _clean(getattr(settings, "passwordless_policy", None)) or POLICY_ALLOWED
    tenants = _user_tenant_ids(userid)
    found = [tenant_policy(tenant) or server for tenant in tenants] or [server]
    if POLICY_FORBIDDEN in found:
        return POLICY_FORBIDDEN
    if POLICY_REQUIRED in found:
        return POLICY_REQUIRED
    return POLICY_ALLOWED


def preference(db: Session, user_id) -> bool:
    """The user's own passwordless opt-in."""
    row = _preference_row(db, user_id)
    return bool(row and row.passwordless_enabled)


def ensure_preference_row(db: Session, user_id):
    """The user's preference row, added (uncommitted) when absent."""
    row = _preference_row(db, user_id)
    if row is None:
        row = UserPasskeyPreference(user_id=user_id, passwordless_enabled=False)
        db.add(row)
        # Visible to the next lookup in this session even without autoflush,
        # so a second call does not add a duplicate row.
        db.flush()
    return row


_ensure_row = ensure_preference_row


def set_preference(db: Session, user_id, enabled: bool) -> None:
    """Record the user's passwordless opt-in; the caller commits."""
    row = _ensure_row(db, user_id)
    row.passwordless_enabled = bool(enabled)
    row.updated_at = _now()


def restart_grace(db: Session, user_id) -> None:
    """An administrator's reset: passwordless off, the grace period anew."""
    row = _ensure_row(db, user_id)
    row.passwordless_enabled = False
    row.grace_from = _now()
    row.updated_at = row.grace_from


def passwordless_enabled(db: Session, settings, user) -> bool:
    """Whether ``user`` may sign in with a passkey alone right now."""
    policy = policy_for_user(settings, user.userid)
    if policy == POLICY_FORBIDDEN:
        return False
    return policy == POLICY_REQUIRED or preference(db, user.id)


# ---------------------------------------------------------------------
# The password sign-in's second step
# ---------------------------------------------------------------------


@dataclass
class LoginGate:
    """What the password sign-in does next for one user."""

    mfa_required: bool = False
    methods: List[str] = field(default_factory=list)
    refuse: Optional[str] = None


def login_gate(db: Session, user) -> LoginGate:
    """Decide the second step after a correct password.

    ``refuse`` set: the sign-in is refused (in scope of the phishing-resistant
    requirement, no passkey, grace period over).  ``mfa_required``: the user
    has a second factor (an authenticator app or a passkey) and ``methods``
    lists what the second step offers, passkey first.  Otherwise the
    password alone signs in (the caller still applies the MFA requirement's
    own grace period).
    """
    settings = mfa_service.get_settings(db)
    enrolled = mfa_service.get_enrollment(db, user.id) is not None
    has_passkey = passkey_service.has_passkey(db, user.id)
    if not has_passkey and overdue(db, settings, user):
        return LoginGate(refuse=REFUSE_PASSKEY_REQUIRED)
    # A disabled (cloned) passkey still makes the second step mandatory.
    if not (enrolled or has_passkey or passkey_service.has_any_passkey(db, user.id)):
        return LoginGate()
    allowed = code_methods_allowed(db, settings, user)
    methods = [METHOD_PASSKEY] if has_passkey else []
    if enrolled and "totp" in allowed:
        methods.append("totp")
    # Backup codes come with the authenticator app or the first passkey.
    if "backup_code" in allowed:
        methods.append("backup_code")
    if "email_otp" in allowed:
        methods.append("email_otp")
    return LoginGate(mfa_required=True, methods=methods)


def has_second_factor(db: Session, user_id) -> bool:
    """An authenticator app or a passkey (a disabled one counts: see
    ``login_gate``)."""
    return mfa_service.is_enrolled(db, user_id) or passkey_service.has_any_passkey(
        db, user_id
    )
