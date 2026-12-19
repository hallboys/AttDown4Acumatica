# Copyright 2026 Hall Boys Inc
# SPDX-License-Identifier: Apache-2.0
"""Run profiles.

``default``
    No extra checks. Whatever ``ACU_URL`` / ``config.yaml`` point at.

``sbx``
    Upgrade-sandbox profile. Pinned to an allowlisted sandbox host, on that
    host's ``Production`` tenant or a ``TEST*`` tenant; anything else is
    refused before a single request is sent. Selected with
    ``attdown --profile sbx ...`` or ``ATTDOWN_PROFILE=sbx``.

An Acumatica SaaS sandbox is a whole-site copy of live, so its ``Production``
tenant has the same name, client IDs and usernames as live ``Production``. Only
the host tells them apart, which is why ``Production`` is accepted solely
together with an allowlisted sandbox host and never on a production host
(same rule as hbh-app-kit decision D37).

The sandbox host list is configuration, not code: ``ACU_SANDBOX_HOSTS``
(comma-separated bare hosts) replaces ``DEFAULT_SANDBOX_HOSTS``. Production
hosts are never accepted, even if someone lists one there.

Tenant detection: an Acumatica connected-app client ID has the form
``<GUID>@<TenantLoginName>`` (SM303010), so the tenant is the part after
``@``. Session-cookie auth names it directly as ``company``. If
``ACU_TENANT`` is also set, every source must agree.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from attdown.config import AcumaticaConfig, OAuthAuthCode, OAuthClientCredentials, SessionAuth

PROFILES = ("default", "sbx")

# Upgrade sandbox Acumatica built for the current upgrade cycle. Override per
# cycle with ACU_SANDBOX_HOSTS rather than editing this.
DEFAULT_SANDBOX_HOSTS: tuple[str, ...] = ("hallboys-sandbox-26-2.acumatica.com",)

# Live hosts. Never valid for the sbx profile, whatever ACU_SANDBOX_HOSTS says.
PRODUCTION_HOSTS: frozenset[str] = frozenset({"hallboys.acumatica.com"})

TEST_TENANT_PREFIX = "TEST"

# The sandbox copy keeps live's tenant name. Allowed under sbx only on a host
# that passed the sandbox-host check (never a production host).
SANDBOX_PRODUCTION_TENANT = "Production"


class ProfileError(RuntimeError):
    """The configured target is not allowed under the active profile."""


def active_profile() -> str:
    raw = (os.environ.get("ATTDOWN_PROFILE") or "default").strip().lower()
    if raw not in PROFILES:
        raise ProfileError(
            f"Unknown ATTDOWN_PROFILE {raw!r}. Valid profiles: {', '.join(PROFILES)}."
        )
    return raw


def is_sbx() -> bool:
    return active_profile() == "sbx"


def sandbox_hosts() -> tuple[str, ...]:
    raw = os.environ.get("ACU_SANDBOX_HOSTS", "")
    hosts = tuple(h.strip().lower() for h in raw.split(",") if h.strip())
    hosts = hosts or DEFAULT_SANDBOX_HOSTS
    bad = [h for h in hosts if h.split(":", 1)[0] in PRODUCTION_HOSTS]
    if bad:
        raise ProfileError(
            f"ACU_SANDBOX_HOSTS lists a production host ({', '.join(bad)}). "
            "The sbx profile never targets production."
        )
    return hosts


def tenant_from_client_id(client_id: str | None) -> str | None:
    """`<GUID>@<Tenant>` → `Tenant`. None if there's no `@` suffix."""
    if not client_id or "@" not in client_id:
        return None
    tenant = client_id.rsplit("@", 1)[1].strip()
    return tenant or None


def _auth_tenant(cfg: AcumaticaConfig) -> tuple[str | None, str]:
    match cfg.auth:
        case OAuthAuthCode() | OAuthClientCredentials():
            return tenant_from_client_id(cfg.auth.client_id), "client ID suffix (@Tenant)"
        case SessionAuth():
            return (cfg.auth.company or None), "session company"
    return None, "auth config"


def check_sbx_target(cfg: AcumaticaConfig, tenant: str | None = None) -> tuple[str, str]:
    """Raise ProfileError unless cfg targets an allowlisted sandbox host, on its
    Production tenant or a TEST* tenant.

    `tenant` is the operator's declared tenant (ACU_TENANT); optional, but if
    given it must match what the auth config implies. Returns (host, tenant).
    """
    parsed = urlparse(cfg.base_url)
    netloc = (parsed.netloc or "").lower()
    if parsed.scheme != "https":
        raise ProfileError(f"sbx profile: base URL must be https, got {cfg.base_url!r}.")
    if "@" in netloc:
        raise ProfileError("sbx profile: base URL must not carry credentials.")
    allowed = sandbox_hosts()
    if netloc in PRODUCTION_HOSTS or netloc.split(":", 1)[0] in PRODUCTION_HOSTS:
        raise ProfileError(f"sbx profile refuses production host {netloc!r}.")
    if netloc not in allowed:
        raise ProfileError(
            f"sbx profile: host {netloc!r} is not an allowlisted sandbox host "
            f"({', '.join(allowed)}). Set ACU_SANDBOX_HOSTS to change the allowlist."
        )

    auth_tenant, source = _auth_tenant(cfg)
    if not auth_tenant:
        raise ProfileError(
            f"sbx profile: cannot tell the tenant from the {source}. "
            "Use the connected app's full client ID (<GUID>@<Tenant>) from SM303010."
        )
    declared = (tenant or "").strip() or None
    if declared and declared.lower() != auth_tenant.lower():
        raise ProfileError(
            f"sbx profile: ACU_TENANT={declared!r} does not match the {source} "
            f"({auth_tenant!r})."
        )
    if not _sbx_tenant_allowed(netloc, allowed, auth_tenant):
        raise ProfileError(
            f"sbx profile refuses tenant {auth_tenant!r}: only {SANDBOX_PRODUCTION_TENANT} "
            f"(on a sandbox host) or {TEST_TENANT_PREFIX}* tenants."
        )
    return netloc, auth_tenant


def _sbx_tenant_allowed(netloc: str, allowed: tuple[str, ...], tenant: str) -> bool:
    if tenant.upper().startswith(TEST_TENANT_PREFIX):
        return True
    # Production only on an allowlisted sandbox host. The host checks above
    # already guarantee this; re-checked here so the tenant rule never depends
    # on the order of the checks.
    host = netloc.split(":", 1)[0]
    return (
        tenant.lower() == SANDBOX_PRODUCTION_TENANT.lower()
        and netloc in allowed
        and netloc not in PRODUCTION_HOSTS
        and host not in PRODUCTION_HOSTS
    )


def enforce(cfg: AcumaticaConfig, tenant: str | None = None) -> None:
    """Apply the active profile's checks to cfg. No-op for the default profile."""
    if is_sbx():
        check_sbx_target(cfg, tenant if tenant is not None else os.environ.get("ACU_TENANT"))


def pinned_host(base_url: str) -> str | None:
    """Under sbx, the only host requests may go to. None under the default profile."""
    if not is_sbx():
        return None
    return (urlparse(base_url).netloc or "").lower()
