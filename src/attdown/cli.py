# Copyright 2026 Hall Boys Inc
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from attdown import auth as auth_module
from attdown.checkpoint import Checkpoint
from attdown.client import AcumaticaClient
from attdown.config import AcumaticaConfig, AppConfig
from attdown.downloader import Downloader
from attdown.sinks import Sink


import sys

from attdown import profile as profile_module


def _env_file_for(profile: str) -> Path:
    """ATTDOWN_ENV_FILE wins; otherwise `.env` (default) or `.env.<profile>`."""
    explicit = os.environ.get("ATTDOWN_ENV_FILE")
    if explicit:
        return Path(explicit)
    return Path(".env") if profile == "default" else Path(f".env.{profile}")


def _load_dotenv(path: Path) -> str | None:
    """Load an env file without overriding vars already set. Returns the path loaded."""
    if not path.is_file():
        return None
    try:
        from dotenv import load_dotenv  # python-dotenv
        load_dotenv(path, override=False)
    except ImportError:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)
    return str(path.resolve())


def _bootstrap_env(profile: str) -> None:
    # Pin a non-default profile before the env file loads (load never overrides).
    # Under "default" leave it unset, so an env file saying ATTDOWN_PROFILE=sbx
    # still switches the guard on.
    if profile != "default":
        os.environ["ATTDOWN_PROFILE"] = profile
    path = _env_file_for(profile)
    loaded = _load_dotenv(path)
    if loaded:
        print(f"[attdown] loaded env from {loaded}", file=sys.stderr)
    else:
        print(
            f"[attdown] no env file found at {path.resolve()} "
            "(set ATTDOWN_ENV_FILE=/path/to/.env, or run from the directory containing it, "
            "or export the vars in your shell)",
            file=sys.stderr,
        )
    # An env file may itself say ATTDOWN_PROFILE=sbx; validate whatever is now active.
    try:
        active = profile_module.active_profile()
    except profile_module.ProfileError as e:
        print(f"[attdown] {e}", file=sys.stderr)
        raise typer.Exit(2) from None
    if active != "default":
        print(f"[attdown] profile: {active}", file=sys.stderr)


app = typer.Typer(
    name="attdown",
    help="AttDown4Acumatica — bulk download attachments from any Acumatica entity.",
)
console = Console()


@app.callback()
def main(
    profile: str = typer.Option(
        "default", "--profile", "-p", envvar="ATTDOWN_PROFILE",
        help="default | sbx. sbx loads .env.sbx and refuses any non-sandbox host, "
             "or a tenant other than Production or TEST*.",
    ),
) -> None:
    """AttDown4Acumatica — bulk download attachments from any Acumatica entity."""
    _bootstrap_env(profile.strip().lower() or "default")


def _enforce_profile(cfg: AcumaticaConfig) -> None:
    try:
        profile_module.enforce(cfg)
    except profile_module.ProfileError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(2) from None


@app.command("gen-secret")
def gen_secret() -> None:
    """Print a random SESSION_SECRET suitable for pasting into .env.

    The web UI refuses to start without SESSION_SECRET set. Run this once,
    copy the line into your .env file, and keep it stable across restarts
    (rotating it logs every user out).
    """
    import secrets as _secrets
    typer.echo(f"SESSION_SECRET={_secrets.token_urlsafe(48)}")


@app.command()
def run(
    config: Path = typer.Option(..., "--config", "-c", exists=True),
    dry_run: bool = typer.Option(False, "--dry-run"),
    only: str | None = typer.Option(None, "--job", help="Run only the named entity"),
) -> None:
    """Run all jobs in the config file."""
    cfg = AppConfig.load(config)
    _enforce_profile(cfg.acumatica)
    asyncio.run(_run(cfg, dry_run=dry_run, only=only))


@app.command()
def entities(
    config: Path = typer.Option(..., "--config", "-c", exists=True),
    with_files: bool = typer.Option(True, "--with-files/--all"),
) -> None:
    """List entities in the configured endpoint. By default only those with a Files sub-entity."""
    cfg = AppConfig.load(config)
    _enforce_profile(cfg.acumatica)
    asyncio.run(_entities(cfg, with_files=with_files))


@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", "--host"),
    port: int = typer.Option(8080, "--port"),
    open_browser: bool = typer.Option(True, "--open-browser/--no-open-browser"),
) -> None:
    """Launch the web UI."""
    import threading
    import time
    import uvicorn
    import webbrowser

    # sbx: fail before binding the port if the env targets anything but the sandbox.
    if profile_module.is_sbx():
        try:
            from attdown.web.app import _cfg
            _cfg()
        except RuntimeError as e:  # ProfileError is a RuntimeError
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(2) from None

    if open_browser:
        # Delay slightly so uvicorn has bound the socket before the browser hits it.
        # 'localhost' works regardless of whether host is 0.0.0.0 or 127.0.0.1.
        def _open() -> None:
            time.sleep(1.2)
            try:
                webbrowser.open(f"http://localhost:{port}/")
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("attdown.web.app:app", host=host, port=port, reload=False)


async def _run(cfg: AppConfig, *, dry_run: bool, only: str | None) -> None:
    ck = Checkpoint(cfg.checkpoint)
    await ck.init()
    sink = Sink.from_uri(cfg.output)
    auther = auth_module.build(cfg.acumatica)

    jobs = [j for j in cfg.jobs if not only or j.entity == only]
    if not jobs:
        console.print("[red]No jobs to run.[/red]")
        raise typer.Exit(1)

    async with AcumaticaClient(
        cfg.acumatica.base_url, cfg.acumatica.endpoint, auther,
        verify=cfg.acumatica.verify_ssl, concurrency=cfg.concurrency,
    ) as client:
        run_id = await ck.start_run(config_text=str(cfg.model_dump()))
        dl = Downloader(client, sink, ck, run_id, concurrency=cfg.concurrency)
        try:
            for job in jobs:
                console.print(f"[bold cyan]→ {job.entity}[/bold cyan] filter={job.filter!r}")
                prog = await dl.run_job(job, dry_run=dry_run)
                console.print(
                    f"  records={prog.total_records} queued={prog.files_queued} "
                    f"done={prog.files_done} skipped={prog.files_skipped} "
                    f"failed={prog.files_failed} bytes={prog.bytes_done:,}"
                )
            await ck.finish_run(run_id, "ok")
        except Exception:
            await ck.finish_run(run_id, "error")
            raise


async def _entities(cfg: AppConfig, *, with_files: bool) -> None:
    auther = auth_module.build(cfg.acumatica)
    async with AcumaticaClient(
        cfg.acumatica.base_url, cfg.acumatica.endpoint, auther, verify=cfg.acumatica.verify_ssl,
    ) as client:
        if with_files:
            names = await client.entities_with_files()
        else:
            data = await client._request("GET", f"/entity/{cfg.acumatica.endpoint}")
            names = sorted(e.get("name") or e.get("Name") or "" for e in data.json().get("entities", []))
    t = Table(title=f"Entities in {cfg.acumatica.endpoint}")
    t.add_column("Entity")
    for n in names:
        t.add_row(n)
    console.print(t)
