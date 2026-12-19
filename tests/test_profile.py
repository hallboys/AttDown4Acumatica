# Copyright 2026 Hall Boys Inc
# SPDX-License-Identifier: Apache-2.0
"""sbx (upgrade-sandbox) profile guard, host pin, and the read-only invariant.

No network: every refusal happens before a request is built.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from attdown import profile
from attdown.config import AcumaticaConfig

SBX_HOST = "hallboys-sandbox-26-2.acumatica.com"
SBX_URL = f"https://{SBX_HOST}"
PROD_URL = "https://hallboys.acumatica.com"
SRC = Path(__file__).resolve().parents[1] / "src" / "attdown"


def _cfg(url: str = SBX_URL, client_id: str = "abc-123@Production", **auth) -> AcumaticaConfig:
    a = {"type": "oauth_auth_code", "client_id": client_id,
         "redirect_uri": "http://localhost:8080/oauth/callback"}
    a.update(auth)
    return AcumaticaConfig(base_url=url, auth=a)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("ATTDOWN_PROFILE", "ACU_SANDBOX_HOSTS", "ACU_TENANT", "ATTDOWN_ENV_FILE"):
        monkeypatch.delenv(k, raising=False)


# ---- guard --------------------------------------------------------------------


def test_tenant_from_client_id():
    assert profile.tenant_from_client_id("A4A2-5282@TEST260606") == "TEST260606"
    assert profile.tenant_from_client_id("no-suffix") is None
    assert profile.tenant_from_client_id("x@") is None
    assert profile.tenant_from_client_id(None) is None


def test_sbx_accepts_sandbox_host_and_production_tenant():
    # The sandbox copy's own Production tenant: the current sbx target.
    assert profile.check_sbx_target(_cfg(), "Production") == (SBX_HOST, "Production")
    # ACU_TENANT is optional; the client ID suffix alone is enough.
    assert profile.check_sbx_target(_cfg())[1] == "Production"
    # Case-insensitive, as Acumatica tenant login names are.
    assert profile.check_sbx_target(_cfg(client_id="x@production"))[1] == "production"


def test_sbx_still_accepts_test_tenants_on_sandbox():
    cfg = _cfg(client_id="abc-123@TEST260606")
    assert profile.check_sbx_target(cfg, "TEST260606") == (SBX_HOST, "TEST260606")
    # Trailing slash and case don't matter.
    assert profile.check_sbx_target(_cfg(url=SBX_URL.upper() + "/"))[0] == SBX_HOST


@pytest.mark.parametrize(
    "url, client_id, tenant, needle",
    [
        (PROD_URL, "x@TEST260606", None, "production host"),
        # Same tenant name, client ID and user as live: only the host separates them.
        (PROD_URL, "x@Production", "Production", "production host"),
        (f"https://{SBX_HOST.upper()}.", "x@Production", None, "not an allowlisted"),
        ("https://other.acumatica.com", "x@Production", None, "not an allowlisted"),
        ("https://other.acumatica.com", "x@TEST260606", None, "not an allowlisted"),
        (f"http://{SBX_HOST}", "x@TEST260606", None, "https"),
        (f"https://{SBX_HOST}:8443", "x@TEST260606", None, "not an allowlisted"),
        (f"https://user:pw@{SBX_HOST}", "x@TEST260606", None, "credentials"),
        (SBX_URL, "x@Production2", None, "refuses tenant"),
        (SBX_URL, "x@Sandbox", None, "refuses tenant"),
        (SBX_URL, "no-tenant-suffix", None, "cannot tell the tenant"),
        (SBX_URL, "x@TEST260606", "Production", "does not match"),
        (SBX_URL, "x@Production", "TEST260606", "does not match"),
    ],
)
def test_sbx_refuses(url, client_id, tenant, needle):
    with pytest.raises(profile.ProfileError, match=needle):
        profile.check_sbx_target(_cfg(url=url, client_id=client_id), tenant)


def test_session_auth_uses_company():
    ok = AcumaticaConfig(base_url=SBX_URL, auth={
        "type": "session", "username": "u", "password": "p", "company": "Production"})
    assert profile.check_sbx_target(ok)[1] == "Production"
    bad = ok.model_copy(update={"auth": ok.auth.model_copy(update={"company": "Sandbox"})})
    with pytest.raises(profile.ProfileError, match="refuses tenant"):
        profile.check_sbx_target(bad)


def test_production_tenant_rule_does_not_depend_on_check_order():
    # Direct check of the tenant rule: Production needs an allowlisted, non-production host.
    allowed = profile.sandbox_hosts()
    assert profile._sbx_tenant_allowed(SBX_HOST, allowed, "Production")
    assert not profile._sbx_tenant_allowed("hallboys.acumatica.com", allowed, "Production")
    assert not profile._sbx_tenant_allowed(
        "hallboys.acumatica.com", allowed + ("hallboys.acumatica.com",), "Production")
    assert not profile._sbx_tenant_allowed("other.acumatica.com", allowed, "Production")
    assert profile._sbx_tenant_allowed("other.acumatica.com", allowed, "TEST1")


def test_sandbox_hosts_override_and_production_never_allowed(monkeypatch):
    monkeypatch.setenv("ACU_SANDBOX_HOSTS", "hallboys-sandbox-27-1.acumatica.com")
    # The override replaces the default list, so the 26-2 host's Production is refused.
    with pytest.raises(profile.ProfileError, match="not an allowlisted"):
        profile.check_sbx_target(_cfg())
    profile.check_sbx_target(_cfg(url="https://hallboys-sandbox-27-1.acumatica.com"))

    monkeypatch.setenv("ACU_SANDBOX_HOSTS", f"{SBX_HOST},hallboys.acumatica.com")
    with pytest.raises(profile.ProfileError, match="production host"):
        profile.check_sbx_target(_cfg(url=PROD_URL))


def test_enforce_is_noop_by_default_and_rejects_unknown(monkeypatch):
    profile.enforce(_cfg(url=PROD_URL, client_id="x@Production"))  # default profile
    monkeypatch.setenv("ATTDOWN_PROFILE", "sbx")
    with pytest.raises(profile.ProfileError):
        profile.enforce(_cfg(url=PROD_URL, client_id="x@Production"))
    monkeypatch.setenv("ACU_TENANT", "TEST999")
    with pytest.raises(profile.ProfileError, match="does not match"):
        profile.enforce(_cfg())
    monkeypatch.setenv("ATTDOWN_PROFILE", "prod")
    with pytest.raises(profile.ProfileError, match="Unknown ATTDOWN_PROFILE"):
        profile.active_profile()


# ---- host pin in the REST client ---------------------------------------------


def test_client_pins_absolute_hrefs_under_sbx(monkeypatch):
    from attdown.client import AcumaticaClient

    monkeypatch.setenv("ATTDOWN_PROFILE", "sbx")
    c = AcumaticaClient(SBX_URL, "Default/25.200.001", auth=None)  # type: ignore[arg-type]
    c._check_pin("/entity/Default/25.200.001/files/abc")  # relative: fine
    c._check_pin(f"{SBX_URL}/entity/Default/25.200.001/files/abc")  # same host: fine
    with pytest.raises(profile.ProfileError, match="refusing request"):
        c._check_pin(f"{PROD_URL}/entity/Default/25.200.001/files/abc")

    monkeypatch.setenv("ATTDOWN_PROFILE", "default")
    unpinned = AcumaticaClient(SBX_URL, "Default/25.200.001", auth=None)  # type: ignore[arg-type]
    unpinned._check_pin(f"{PROD_URL}/x")  # default profile: unchanged behaviour


# ---- web app and CLI refuse at startup ----------------------------------------


def _import_web(extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ACU_", "ATTDOWN_"))}
    env.update({"SESSION_SECRET": "t" * 48,
                "ACU_REDIRECT_URI": "http://localhost:8080/oauth/callback"})
    env.update(extra)
    code = ("import attdown.web.app as m; "
            "print(m.templates.env.globals.get('sbx_banner')); "
            "print(m._default_download_dir().name)")
    return subprocess.run([sys.executable, "-c", code], check=False, env=env,
                          capture_output=True, text=True)


def test_web_refuses_production_under_sbx():
    proc = _import_web({"ATTDOWN_PROFILE": "sbx", "ACU_URL": PROD_URL,
                        "ACU_CLIENT_ID": "x@Production"})
    assert proc.returncode != 0
    assert "refuses production host" in proc.stderr


def test_web_starts_on_sandbox_with_banner():
    proc = _import_web({"ATTDOWN_PROFILE": "sbx", "ACU_URL": SBX_URL,
                        "ACU_CLIENT_ID": "x@Production", "ACU_TENANT": "Production"})
    assert proc.returncode == 0, proc.stderr
    banner, folder = proc.stdout.strip().splitlines()
    assert SBX_HOST in banner and "Production" in banner
    # ~/Downloads/attdown-sbx, ~/attdown-sbx-downloads or ./downloads-sbx (no ~/Downloads on CI)
    assert "-sbx" in folder


def test_cli_refuses_disallowed_tenant(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from attdown.cli import app

    monkeypatch.chdir(tmp_path)  # no .env.sbx here; nothing else gets loaded
    monkeypatch.setenv("ATTDOWN_PROFILE", "default")  # restored after the test
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        f"acumatica:\n  base_url: {SBX_URL}\n  auth:\n"
        "    type: oauth_client_credentials\n    client_id: x@Sandbox\n"
        "    client_secret: s\noutput: file:///tmp/x\n"
    )
    result = CliRunner().invoke(app, ["--profile", "sbx", "entities", "--config", str(cfg)])
    assert result.exit_code == 2, result.output
    assert "refuses tenant" in result.output


# ---- read-only invariant ------------------------------------------------------


def test_acumatica_access_is_read_only():
    """AttDown must never modify or delete anything in Acumatica.

    All tenants (live and sandbox) share one attachment blob store, so a delete
    anywhere deletes the production file. Every REST call goes through
    AcumaticaClient._request with GET; the only POSTs are OAuth token / login /
    logout in auth.py. Fail loudly if that changes.
    """
    sources = {p.relative_to(SRC).as_posix(): p.read_text() for p in SRC.rglob("*.py")}
    # `@app.post(...)` etc. are this app's own local routes, not Acumatica calls.
    sources = {k: re.sub(r"@app\.\w+\(", "@route(", v) for k, v in sources.items()}
    for name, text in sources.items():
        assert not re.search(r"\.(put|patch|delete)\(", text), name
        for method in re.findall(r"_request\(\s*\"(\w+)\"", text):
            assert method == "GET", f"{name}: _request({method!r})"
        if name != "auth.py":
            assert ".post(" not in text, f"{name}: POST outside auth.py"
            continue
        for url in re.findall(r"\.post\(\s*f?\"([^\"]+)\"", text):
            assert re.search(r"/identity/connect/token|/entity/auth/log(in|out)", url), url
