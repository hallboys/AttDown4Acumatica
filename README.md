# AttDown4Acumatica

**Bulk attachment downloader for Acumatica ERP — any entity, any filter, any destination.**

Acumatica's UI lets you view attachments one record at a time. Auditors, compliance teams, and anyone doing an annual document pull want them in bulk. AttDown4Acumatica walks any contract-based REST entity that exposes `Files`, pages through matching records, and streams the attachments to local disk, S3, Azure Blob, GCS, or (stubbed) SharePoint.

## This is a local web server — run it on your own workstation

`attdown serve` starts a **local FastAPI server** bound to `http://localhost:8080`. Open it in your own browser, log into your Acumatica tenant through the OAuth redirect, and the server running on your laptop streams attachments straight from Acumatica to your chosen destination. **The web UI is designed to be run locally, not deployed to a shared host.** We strongly recommend against hosting it on a public server for anything other than a single-tenant, single-user internal deployment behind your VPN.

Why local-first:

- **Data sensitivity.** Attachments are invoices, vendor W-9s, subcontractor compliance docs, signed contracts — often PII or SOX/regulated material. Keeping the fetch-and-save pipeline entirely on your workstation means none of that content ever transits a third-party intermediary host. Your Acumatica tenant → your laptop → your sink.
- **OAuth redirect URIs are per Connected App.** `ACU_REDIRECT_URI` must match a URI registered in **Acumatica → SM303010** exactly. `http://localhost:8080/oauth/callback` keeps the setup trivial and per-user. Shared-host deploys need a proper HTTPS domain registered in SM303010 and a plan for cookies, which is a lot of complexity to take on for a bulk-export tool.
- **CORS.** A browser-only SPA talking directly to Acumatica would need the tenant admin to whitelist your UI origin. The local server is a same-origin proxy — no CORS config on the tenant, no blocked preflights.
- **Concurrent-session license cap.** Acumatica caps concurrent logins per user. Running the UI locally means your human session is *your* session; it doesn't contend with other UI users or with the headless CLI (which uses a dedicated client-credentials proxy user).
- **Cloud destination credentials.** If you export to S3 / Azure / GCS, the bucket creds live in `.env` on your machine — never uploaded, never shared. Same for `SESSION_SECRET`.
- **Session hygiene.** The UI enforces a 30-minute idle timeout and scopes job runs per-user; these are meaningful on your own workstation. On a shared multi-tenant host you'd want significantly more than that (mTLS, SSO in front, a WAF), which is out of scope here.

If you need fully unattended / multi-user, use the **CLI** (`attdown run --config ...`) with OAuth Client Credentials — that path is designed for cron, Azure Container Apps Jobs, ECS, etc.

> Copyright 2026 Hall Boys Inc. Apache-2.0 licensed. Contributions welcome.

## Features

- **Works on any entity with a `Files` sub-entity** — Bills, Invoices, Sales Orders, Purchase Orders, Projects, Cases, Payments, Subcontracts, Compliance Documents (via endpoint extension), ...
- **Two interfaces, one codebase**
  - **Web UI** — point-and-click with OAuth-gated login, live progress, filter preview.
  - **CLI** — `attdown run --config config.yaml` for cron / Azure Container Apps Jobs / ECS.
- **Filter flexibly**
  - OData `$filter` (dates, status, substring, etc.).
  - Match list — paste or upload a CSV of IDs (e.g. VendorIDs).
  - Combine both with `AND` for narrow targeting.
- **Auth via Acumatica itself** — OAuth 2.0 Authorization Code + PKCE for the UI; Client Credentials for headless jobs. No separate app password.
- **Pluggable destinations** — one URI scheme per destination, backed by [fsspec](https://filesystem-spec.readthedocs.io/).
- **Resumable** — SQLite checkpoint dedupes across runs; auto-revalidates file existence for local outputs; "Force re-download" overrides on demand.
- **Path templates** — `{entity}/{Vendor}/{ReferenceNbr}/{filename}` with case filters: `|lower`, `|upper`, `|title`, `|slug`.
- **Concurrent** — parallel downloads with a configurable semaphore; throttles to your Acumatica concurrent-request license.

## Install

### Prebuilt binary (recommended)

Download your platform's binary from the [Releases](https://github.com/hallboys/AttDown4Acumatica/releases) page — macOS arm64, Windows x64, or Linux x64. No Python needed. See [docs/install.md](docs/install.md) for Gatekeeper/SmartScreen notes and per-OS details.

Release binaries are platform-tagged. The filename tells you which one to download:

| Platform | Filename |
|---|---|
| macOS (Apple Silicon / Rosetta) | `attdown-macos-arm64` |
| Linux x86_64 | `attdown-linux-x64` |
| Windows x64 | `attdown-windows-x64.exe` |

Examples below use `./attdown-macos-arm64`; substitute whichever one you downloaded.

### Docker or Python

Pick whichever fits. See the [advanced setup](#advanced-run-from-source) below or the [full install guide](docs/install.md).

---

## Quick start

### 1. Prereqs on your Acumatica tenant (once)

1. **Integration → Connected Applications (SM303010)** →
   - Create a Connected Application.
   - **Flow: Authorization Code.**
   - **Redirect URI:** `http://localhost:8080/oauth/callback`.
   - Save the client ID (and secret, if you set one).
2. (Only if you need entities beyond stock Default, e.g. `ComplianceDocument`) **Extend the endpoint** — see [endpoint-extensions/ComplianceDocument.md](endpoint-extensions/ComplianceDocument.md). For AP/AR/Projects/Sales/etc., stock Default works out of the box.

### 2. Binary — the non-technical path (recommended)

No Python, no Docker, no git. Pick your platform below; the binary name includes OS+arch.

**macOS (Apple Silicon):**
```bash
# 1. Download attdown-macos-arm64 from the Releases page into, say, ~/attdown/
cd ~/attdown

# 2. macOS quarantines unsigned downloads — strip the flag once:
xattr -d com.apple.quarantine ./attdown-macos-arm64
chmod +x ./attdown-macos-arm64

# 3. Generate a SESSION_SECRET:
./attdown-macos-arm64 gen-secret
# → prints: SESSION_SECRET=<random-long-string>

# 4. Create .env in the SAME folder as the binary:
cat > .env <<EOF
ACU_URL=https://your-tenant.acumatica.com
ACU_CLIENT_ID=<paste from SM303010>
ACU_CLIENT_SECRET=<paste from SM303010, or leave blank for PKCE public client>
ACU_REDIRECT_URI=http://localhost:8080/oauth/callback
SESSION_SECRET=<paste the line printed by gen-secret>
EOF

# 5. Start the server:
./attdown-macos-arm64 serve
# Your browser opens http://localhost:8080 → log in through Acumatica → ready.
```

**Linux x64:** same as macOS, but skip step 2 (`xattr`) — it's a macOS-only step. Use `./attdown-linux-x64` in every command.

**Windows x64:** open PowerShell in the folder you put `attdown-windows-x64.exe` in.
```powershell
# 1. Generate a SESSION_SECRET:
.\attdown-windows-x64.exe gen-secret
# → prints: SESSION_SECRET=<random-long-string>

# 2. Create .env in the same folder (Notepad works, or:):
@"
ACU_URL=https://your-tenant.acumatica.com
ACU_CLIENT_ID=<paste from SM303010>
ACU_CLIENT_SECRET=<paste from SM303010, or leave blank for PKCE>
ACU_REDIRECT_URI=http://localhost:8080/oauth/callback
SESSION_SECRET=<paste the line from gen-secret>
"@ | Out-File -Encoding utf8 .env

# 3. Start:
.\attdown-windows-x64.exe serve
```
If SmartScreen warns about an unrecognized publisher, click **More info → Run anyway** (the binary is unsigned; notarization/codesigning is on the roadmap).

> **Where does `.env` live?** By default `attdown` reads `.env` from the **current working directory** — so the simplest setup is to put the binary and `.env` in the same folder and run from there. If you'd rather keep `.env` elsewhere (e.g. `~/.attdown/.env`), set the `ATTDOWN_ENV_FILE` env var to its absolute path before running.

### 3. Advanced: Docker (no Python on host)

```bash
git clone https://github.com/hallboys/AttDown4Acumatica.git
cd AttDown4Acumatica
cp .env.example .env                          # edit as in step 2 above
docker compose up
# UI on http://localhost:8080; downloads land in ./data
```

### 4. Advanced: run from source

Use this if you're contributing, debugging, or want the bleeding-edge `main`:

```bash
git clone https://github.com/hallboys/AttDown4Acumatica.git
cd AttDown4Acumatica

python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[all]"

cp .env.example .env
# Fill in ACU_URL, ACU_CLIENT_ID, ACU_CLIENT_SECRET, ACU_REDIRECT_URI.
# For SESSION_SECRET:
attdown gen-secret   # or: python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
# paste the line into .env

attdown serve
```

### 5. Advanced: run headless (cron / ACA Job / ECS)

Use OAuth **Client Credentials** in `config.yaml` — a proxy-user service identity, no human in the loop:

```yaml
acumatica:
  base_url: https://your-tenant.acumatica.com
  endpoint: Default/24.200.001
  auth:
    type: oauth_client_credentials
    client_id: ${ACU_CLIENT_ID}
    client_secret: ${ACU_CLIENT_SECRET}

output: ${OUTPUT_URI}       # file://, s3://, az://, gs://
concurrency: 4

jobs:
  - entity: Bill
    filter: "Date ge datetimeoffset'2026-01-01T00:00:00Z' and Status ne 'Draft'"
    path: "ap/{Vendor}/{ReferenceNbr}/{filename}"
```

```bash
attdown run --config config.yaml
attdown run --config config.yaml --dry-run
attdown run --config config.yaml --job Bill
```

## CLI

```
attdown serve [--host 0.0.0.0] [--port 8080]   # Web UI
attdown gen-secret                              # Print a fresh SESSION_SECRET= line
attdown run --config config.yaml                # Run all jobs
attdown run --config config.yaml --dry-run      # Plan, don't download
attdown run --config config.yaml --job Bill     # Only one job
attdown entities --config config.yaml           # List entities with Files
attdown --profile sbx serve                     # Upgrade sandbox only (see "Upgrade sandbox")
```

On binary installs, replace `attdown` with the filename you downloaded (e.g. `./attdown-macos-arm64`, `./attdown-linux-x64`, or `.\attdown-windows-x64.exe`).

## Destinations (output URI)

| Scheme | Example | Needs |
|---|---|---|
| Local | `file:///Users/you/Downloads/acu` | — |
| AWS S3 | `s3://bucket/prefix` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (or instance profile) |
| Azure Blob | `az://container/prefix` | `AZURE_STORAGE_CONNECTION_STRING` (or managed identity) |
| Google Cloud Storage | `gs://bucket/prefix` | `GOOGLE_APPLICATION_CREDENTIALS` |
| SharePoint | `sharepoint://site/library/folder` | Stubbed — Graph API sink planned |

> `file://` takes **three slashes**: `file://` + absolute path starting with `/`.
> For Docker, mount a host folder to `/data` and set `OUTPUT_URI=file:///data`.

## Filters

Two ways to select records, usable together:

### OData `$filter`
Standard Acumatica OData v3 syntax:
```
Status eq 'Open'
Date ge datetimeoffset'2026-01-01T00:00:00Z'
substringof('ACME', Vendor)
Project eq 'JOB123' and Status ne 'Void'
```
Do **not** use `in`, `contains`, `toupper`, `tolower` — those are v4 and return 400.

### Match list (CSV / paste)
Paste IDs or upload a CSV. Each chunk becomes `(Field eq 'a' or Field eq 'b' ...) and (your OData filter)`.

YAML form:
```yaml
- entity: Bill
  filter: "Date ge datetimeoffset'2026-01-01T00:00:00Z'"
  match:
    field: Vendor
    from_csv: vendors.csv     # relative to config file
    column: VendorID          # or integer index
    chunk_size: 50
  path: ap/{Vendor}/{ReferenceNbr}/{filename}
```

## Path templates

`{FieldName}` placeholders for any top-level field returned by Acumatica. Plus `{entity}` and `{filename}`.

Case filters:
- `{VendorName|lower}`
- `{VendorName|upper}`
- `{VendorName|title}`
- `{VendorName|slug}` — lowercase, spaces → `-`

The sanitizer preserves spaces, parens, `&`, `'`, `,` — only characters Windows or POSIX actually reject (`< > : " | ? *` and control chars) become `_`.

## Checkpointing

Every successful download is recorded in a SQLite DB:
- Co-located with local output: `<output>/.attdown-state.sqlite`
- Cloud output: `~/.attdown/state.sqlite`
- Override with `CHECKPOINT_URI=file:///abs/path.sqlite`

Re-runs skip files already marked `ok`. For local sinks, the skip is automatically revoked if the file has been deleted on disk. The run page shows the checkpoint path; delete it for a clean slate, or tick **Force re-download** on the job form to bypass for one run.

## Upgrade sandbox

Before each Acumatica upgrade, Acumatica builds an upgrade sandbox: a copy of the live site on the new version. The `sbx` profile points AttDown at that sandbox so its attachment reads can be re-tested every upgrade cycle.

**Current cycle (26R2):**
- Host `https://hallboys-sandbox-26-2.acumatica.com`, build 26.200.0334, serving `Default/25.200.001`.
- It is a copy of the live site taken on 2026-11-06.
- Test in the sandbox's own **`Production`** tenant. Its data is live Production as of 2026-11-06. (Moved from the sandbox's other tenant, `TEST260606`, data as of about 2026-06-05, on 2026-12-18.)
- Anything created in Acumatica after 2026-11-06 (records, connected apps, users) is not in the sandbox.

> **Same tenant name as live.** The sandbox's `Production` has the same tenant name, client IDs and usernames as live `Production` on `hallboys.acumatica.com`. The host is the only thing that separates them, so the `sbx` profile pins the host (below). Create or check the connected app and the user **in the sandbox**, never on the live site.

> **Read-only, and it must stay that way.** All tenants, live and sandbox, share one attachment store (Azure Blob). Deleting an attachment in the sandbox deletes the production file. AttDown only sends `GET`s to Acumatica, apart from the OAuth token, login and logout calls. `tests/test_profile.py::test_acumatica_access_is_read_only` fails if a write or delete call is added.
>
> The same applies to people testing by hand: never delete an attachment in the sandbox UI. Attachments are often regulated material (W-9s, contracts). Decisions about handling them, including how long downloaded copies may be kept, belong with the responsible officer.

### What the `sbx` profile does

Select it with `attdown --profile sbx …` or `ATTDOWN_PROFILE=sbx`.

- **Env file.** Loads `.env.sbx` instead of `.env`. `ATTDOWN_ENV_FILE` still wins if it is set.
- **Host guard.** Refuses to start unless `ACU_URL` is `https://` on an allowlisted sandbox host.
  - The allowlist is `ACU_SANDBOX_HOSTS`, or the built-in default (`hallboys-sandbox-26-2.acumatica.com`).
  - The live host `hallboys.acumatica.com` is always refused, even if it is listed.
- **Tenant guard.** Accepts the sandbox's `Production` tenant, which is allowed only because the host guard has already limited the host to the sandbox allowlist, or a tenant whose name starts with `TEST`. Refuses any other tenant.
  - The tenant is read from the connected app's client ID: SM303010 client IDs have the form `<GUID>@<Tenant>`. For session-cookie auth in `config.yaml`, it is read from `company`.
  - If `ACU_TENANT` is set, it must match.
- **Host pin.** Every request, including absolute file `href`s, must go to the sandbox host. Anything else is refused.
- **Separate output.** The web UI shows an amber `UPGRADE SANDBOX · host · tenant` banner. The job form defaults to `~/Downloads/attdown-sbx`, so sandbox files and their checkpoint never mix with live downloads.

The guard runs at startup for `serve`, `run` and `entities`, and again on every web request.

### Setup (once per upgrade cycle)

1. **Find out whether a connected app exists in the sandbox's `Production`.** Sign in to `https://hallboys-sandbox-26-2.acumatica.com` (check the address bar: not `hallboys.acumatica.com`) and open Integration → Connected Applications (SM303010) in its `Production` tenant.
   - The sandbox is a copy, so an AttDown app that existed in live `Production` before 2026-11-06 is already there, with the same client ID.
   - If none exists, create one **in the sandbox**: OAuth 2.0 Flow = **Authorization Code**, redirect URI `http://localhost:8080/oauth/callback` (exactly).
   - Copy the full client ID, including `@Production`, and the secret if you added one.
2. **Check the user.** The person signing in must exist in the sandbox's `Production` and have access to the screens behind the entities being tested. Users created after 2026-11-06 are missing.
3. **Create `.env.sbx`.** Copy the example: `cp .env.sbx.example .env.sbx` (it's gitignored). Then fill in:
   - `ACU_CLIENT_ID`: the full `<GUID>@Production` from the sandbox;
   - `ACU_CLIENT_SECRET`: only if the app has one;
   - `SESSION_SECRET`: from `attdown gen-secret`.

   Keep `ACU_URL`, `ACU_TENANT=Production` and `ACU_ENDPOINT=Default/25.200.001` as given. `ACU_URL` is the only thing keeping these credentials off live.
4. **Start it:** `attdown --profile sbx serve`. On binary installs: `./attdown-macos-arm64 --profile sbx serve`.
   - The amber sandbox banner should show.
   - A refusal message instead means `.env.sbx` points somewhere the guard doesn't allow. Fix the file; don't loosen the guard.
5. **Read check: sandbox `Production` vs live `Production`.**
   1. Pick 3–5 records that have attachments and were created **before 2026-11-06**, so they exist on both sites.
   2. **Sandbox run.** Under `--profile sbx`, run one job with a match list on those records. Use the default path template `{entity}/{id}/{filename}`, and let the output default to `~/Downloads/attdown-sbx`.
   3. Stop the server. Both runs use port 8080, the same redirect and the same session cookie, so run them one after the other and log out between them.
   4. **Live run.** Start it with the default profile and your normal `.env` for live `Production` (AttDown only reads). Run the same job, with the same entity, match list, path template and endpoint version, into a different folder such as `~/Downloads/attdown`.
   5. Compare file counts and names. Record GUIDs are copied with the site, so the paths should line up:
      ```bash
      diff <(cd ~/Downloads/attdown-sbx && find . -type f ! -name '.attdown-state*' | sort) \
           <(cd ~/Downloads/attdown     && find . -type f ! -name '.attdown-state*' | sort)
      ```
      No output means the same files on both sides. The run pages also show per-run counts (records, queued, done, failed).
6. **Expect one known difference.** Storage is shared, so files created after 2026-11-06 may still show in the sandbox, while their records do not. Count a mismatch only for records and files that predate 2026-11-06. Anything else (a missing pre-copy file, a renamed file, a run that fails on the new version) is a finding to report.
7. **Clean up the local copies** as the responsible officer directs. Never delete anything in Acumatica.

### Next upgrade cycle

- Set `ACU_SANDBOX_HOSTS` to the new sandbox host (or update `DEFAULT_SANDBOX_HOSTS` in `src/attdown/profile.py`).
- Update `ACU_URL`, `ACU_TENANT`, the client ID's `@Tenant` and `ACU_ENDPOINT` in `.env.sbx`.
- Repeat the setup above, using the new copy date in place of 2026-11-06.

The profile name `sbx` stays the same every cycle.

## Deployments

| Mode | Where it runs | Folder picker | Notes |
|---|---|---|---|
| Local Python | Your laptop | Yes | `attdown serve` — fastest dev loop |
| Local Docker | Your laptop | Yes (inside container) | `docker compose up` |
| Azure Container Apps Job | Azure | Set `ATTDOWN_FS_BROWSER=off` | Use a cloud URI for output |
| ECS / k8s / VM | Anywhere | Set `ATTDOWN_FS_BROWSER=off` | Use a cloud URI for output |

For remote deployments, disable the filesystem browser with `ATTDOWN_FS_BROWSER=off`; it's useless on ephemeral container storage and misleads users into picking a doomed path.

## Environment variables

| Var | Purpose | Default |
|---|---|---|
| `ACU_URL` | Tenant base URL | — (required) |
| `ACU_ENDPOINT` | Contract endpoint + version | `Default/24.200.001` |
| `ACU_CLIENT_ID` | Connected App ID | — (required for UI) |
| `ACU_CLIENT_SECRET` | Connected App secret | — |
| `ACU_REDIRECT_URI` | OAuth callback | `http://localhost:8080/oauth/callback` |
| `SESSION_SECRET` | Signs the UI session cookie | — (**required**; server refuses to start without it) |
| `OUTPUT_URI` | Default download destination | `file://~/Downloads/attdown` |
| `CHECKPOINT_URI` | SQLite path | auto |
| `ATTDOWN_FS_BROWSER` | `off` hides folder picker | `on` |
| `ATTDOWN_ENV_FILE` | Alternate `.env` path | `./.env` (`./.env.sbx` under `--profile sbx`) |
| `ATTDOWN_PROFILE` | `default` or `sbx` (same as `--profile`) | `default` |
| `ACU_TENANT` | sbx: declared tenant; must match the client ID's `@Tenant`, and be `Production` (sandbox host only) or start with `TEST` | — |
| `ACU_SANDBOX_HOSTS` | sbx: comma-separated allowlist of sandbox hosts | `hallboys-sandbox-26-2.acumatica.com` |
| `HTTPS_ONLY` | `Secure` flag on session cookie | `false` |

## Contributing

1. Fork, branch, PR.
2. New Python files get an SPDX Apache-2.0 header:
   ```python
   # Copyright 2026 Hall Boys Inc
   # SPDX-License-Identifier: Apache-2.0
   ```
3. Don't hit live Acumatica in tests — mock responses at the httpx boundary.
4. Keep commits small and imperative ("Add X", "Fix Y"). Bundle no refactors with features.
5. Run smoke tests: `pytest -q`.

See [CLAUDE.md](CLAUDE.md) for architecture notes, Acumatica quirks, and the list of things not to casually change.

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attribution. Copyright 2026 Hall Boys Inc.
