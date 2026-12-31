>[!Note]
> The beta version of this tool is hosted at https://toxtempassistant.vhp4safety.nl and can be accessed free of charge with a local username and password, or with your ORCID iD.

# ToxTempAssistant 
See the [local MCP preview](MCP.md) to use a researcher's own AI with an offline draft or an authenticated assay checkout.

LLM based web-app to assist users in drafting an annotated toxicity test method template (ToxTemp). 

ToxTemp "was developed (i) to fulfill all requirements of GD211, (ii) to guide the user concerning the types of answers and detail of information required, (iii) >to include acceptance criteria for test elements, and (iv) to define the cells sufficiently and transparently." [1]

## TOC
- [ToxTempAssistant](#toxtempassistant)
  - [TOC](#toc)
  - [Spin up server with docker](#spin-up-server-with-docker)
    - [Azure AI Foundry — add a model](#azure-ai-foundry--add-a-model)
    - [Get ORCID iD credentials](#get-orcid-id-credentials)
    - [Create Certificate](#create-certificate)
    - [MinIO setup](#minio-setup)
  - [Backup architecture](#backup-architecture)
  - [Production deployment](#production-deployment)
  - [Workspaces and data ownership](#workspaces-and-data-ownership)
  - [License](#license)
  - [Maintainer](#maintainer)
  - [How to cite](#how-to-cite)
  - [References](#references)
  - [Contribute](#contribute)
    - [Poetry for Dependency Management](#poetry-for-dependency-management)
    - [Running Tests with Pytest](#running-tests-with-pytest)
    - [Ruff for Linting](#ruff-for-linting)
    - [Conventional Commits](#conventional-commits)
    - [Git Pre-Commit Hooks](#git-pre-commit-hooks)
    - [Pull Requests (PRs)](#pull-requests-prs)

## Authentication rollout (django-allauth)

Rollout policy lives in `Config` in `myocyte/toxtempass/__init__.py`. The five non-secret flags, date and support address are not environment variables. Apply changes through a reviewed release to all web and worker instances; changing `.env` alone will not change these policies. For an urgent mail pause, stop campaign workers until the disabled build is running. Never put keys in `Config`.

Before upgrading, provision `MFA_ENCRYPTION_KEY` in the deployment secret store, distinct from `SECRET_KEY`. Use one persistent Fernet key per environment, shared by web and workers. Generate it once with `cryptography.fernet.Fernet.generate_key()` in a private provisioning environment. Never commit or log it. Retain it separately from database backups; replacing it without first re-encrypting the authenticator data makes enrolled factors unreadable. Only isolated test runs generate an ephemeral key. Check SMTP delivery, host time synchronization and ORCID callback registration (`/orcid/callback/`, sandbox in debug) before rollout.

1. Rehearse `python3 manage.py migrate` on an isolated copy, including migration 0057. It preserves Person IDs and password hashes, imports the actual email verification evidence (not staff privileges), and records pending historical ORCID identifiers without granting login. Resolve case-insensitive email collisions before retrying. Do not run old and new login handlers concurrently. Existing browser sessions will require a new login. Do not roll back to pre-MFA authentication once enrollment begins.
2. Test password and ORCID login, verified email changes, recovery and staff access. Signup retains the existing confirmation link and restricted onboarding. Subsequent sign-ins with unconfirmed addresses require an email code. Account → Security offers TOTP and one-time recovery codes. Store recovery codes separately. Staff and superusers must enroll before normal access; enrollment remains optional for researchers. Admin sign-in uses the same login stages as the site.
3. Sessions expire from login after 7 days for researchers, 24 hours for workspace owners/admins, 12 hours for staff or 8 hours for superusers, whichever is shortest. A role promotion can shorten an existing deadline. After 15 minutes confirm identity again before connecting/disconnecting ORCID or issuing a personal grant or workspace token, then retry the action. API grant lifetimes are independent.
4. For [#381](https://github.com/johannehouweling/toxtempassistant/issues/381), `Config._orcid_transition_enabled = True` enables reconnection on deployment through 30 March 2027 inclusive. Eligible returning researchers authorize ORCID, confirm a separate code sent to their verified email and complete any MFA. After the cutoff, sign in by password and reconnect under Account, or seek assisted recovery. Established links remain usable. Reconnection does **not** start campaign reminders.

### Initial production cutover (#391, #392)

**Do not merge until the operator signs off.** A successful push to main can trigger a release. The live ORCID sandbox exercise was deferred, not passed. Rehearse locally with synthetic data, then use a supervised production acceptance window only with explicit approval. Do not register fictional ORCID records in production.

1. Name the release operator, second administrator and support contact. Notify users to save edits and expect a fresh login. Check a recent recoverable backup, privately reconcile any ambiguous emails, and prepare a compatible forward fix. Verify clocks, mail relay delivery to an approved test mailbox and the production ORCID registration. Keep sandbox credentials and DEBUG out of production.
2. Provision the dedicated key above before startup. Confirm web and worker instances reference the same secret version. Keep recovery copies access-controlled and separate from the database. For rotation, require a reviewed re-encryption procedure tested on an isolated copy, with old and new keys available until all data and retained backups are accounted for. This release does not automate rotation.
3. For this first cutover only, agree the shared last day, enable reconnection, require staff enrollment and leave campaign delivery off, and run the following **inside a private candidate environment**, using the intended deployment settings. Use an isolated working directory and bypass the normal container startup script so it cannot run migrations. Never print the environment or attach raw logs to GitHub.

```sh
python3 manage.py check --deploy --fail-level WARNING
python3 manage.py check_auth_rollout
```

The second check is an operator preflight, not a permanent startup gate. It expects `Config._orcid_transition_enabled = True`, `Config._orcid_campaign_enabled = False`, `Config._staff_mfa_required = True`, an unexpired date, production provider settings, HTTPS origin and SMTP configuration. Compare the reported callback with the production registration including `/orcid/callback/`. Neither check validates external credentials, key persistence, mail delivery or database contents. Do not enable campaign mail to test delivery.

4. After approved deployment, verify release health and password access first. With consenting maintainers and a non-confidential test workspace, cancel ORCID once, reconnect an existing account using its registered mailbox, then repeat sign-in. Confirm the same account, scientific attribution, permissions and history. Enroll one authenticator, store recovery codes, and verify password and ORCID MFA after a controlled restart. Keep a second administrator available throughout. Do not unlink a sole sign-in method or change a researcher's account for testing.
5. Stop on a failed migration, identity mismatch, duplicate account, lost permissions, failed mail or inability to sign in. Pause further enrollment activity and communication, restrict access operationally if needed, and escalate to the release owner. Do not run the old authentication implementation against enrolled accounts. Use a compatible recovery release with the same key. Record only aggregate outcomes, reviewer and date in #391 and #392. Campaign delivery requires separate approval under #381.

### Authentication maintenance boundaries (#399)

Allauth owns ORCID OAuth, login stages, TOTP, recovery codes and browser session management. `LoginView` supplies the existing JSON form and safe return URL; signup retains ROR, terms and admission handling. The application still issues confirmation and email-change links through `notifications` and `utilities`; `account` requires proof before switching a pending address. `Person.email_confirmed_at` records actual confirmation. The primary `EmailAddress` projection and allauth confirmation signal bridge both workflows. Staff access rules are not evidence of verification. Keep the bridge until a single write path and parity tests are in place.

Do not remove existing link handlers at cutover. When replacing an issuer, drain queued sends and retries first, keep the route and signing configuration for at least the full lifetime after the last send (currently three days for email links and one hour for password resets), and test both valid and expired links. Preserve applied migrations, Guardian permissions and historical attribution. Retiring this bridge is distinct from removing #381.

### Combined account campaign (#381)

Campaign delivery is enabled only for `https://toxtempassistant.vhp4safety.nl` outside debug and test mode, independently of reconnection. Before deploying the launch release, use `python3 manage.py transition_campaign --dry-run --wave 0 --limit 1000` for aggregate counts of up to 1,000 candidates, not a mailing. Repeat for waves 30, 60 and 83. Confirm that `Config.maintainer_email` is monitored and `SITE_URL` is canonical. Do not run the old standalone confirmation mailing. Obtain explicit approval for dates, audience and both message formats before deployment: the periodic workers start automatically within the campaign window.

The shared periodic job queues up to 50 candidates per tick. Day 0 is 90 days before the last date. Only the latest due wave runs, not a backlog; day 83 is ORCID-only. Each delivery and retry uses current eligibility, skips completed users and excludes staff. `python3 manage.py transition_campaign --status` shows aggregate wave and delivery counts. Reminders are account mail, not a general announcement. New signup deletion timers are unchanged.

To pause, set `Config._orcid_campaign_enabled = False` across workers and allow in-flight sends to settle. To retire, also disable the transition, review status and use `python3 manage.py transition_campaign --cancel-pending` twice; the second run should report zero. Confirm zero pending/sending rows after restart. Preserve delivery history. Remove the `transition_campaign` module and command, three `email/transition*` templates, `Config._orcid_campaign_*` settings, security page deadline and context hook, and notification registry, builder, scheduling and pause hooks for `orcid_transition_381`. Keep the ordinary pending-row filter, shared dispatcher and other email types intact.

**Retirement inventory (#381):** Disable first. Let all pending allauth login stages expire before removing hooks. Keep `account_confirm_login_code` for ordinary email verification. Remove the temporary pending-login cleanup from `session_policy`. Remove the temporary `orcid_transition` module, the two transition settings, and the `AccountAdapter` stage and code-condition for `reconnect_orcid`. Keep the existing-person guard in `OrcidAdapter`, returning the reconnection instructions instead of calling `begin`. Remove writes to `legacy_orcid_pending` on connect/unlink. Only after the rollback window, drop that field in a new migration; retain 0057, `orcid_id`, allauth records and scientific data. Test upgrade, new install and established login again. Never purge the shared mail queue.

### Session and staff recovery checklist (#396, #395)

Save edits before switching roles or browsers. After a release sign-out or a shortened session, sign in again and check the latest saved revision before resuming. Account → Active sessions ends **all other browsers**, not one selected device. Revoke MCP access and workspace tokens separately. After confirming your identity, repeat the intended action once; the browser does not automatically issue credentials. Report unexpected sign-outs to support with the time and action, never cookies or codes.

**Enrollment notice (send separately to staff):** Confirm your registered address, then open Account → Security → Set up authenticator app. Store the one-time recovery codes separately from your phone. Verify sign-in in another browser before closing the first one. Never send anyone the QR image, setup key, password or recovery codes.

`Config._staff_mfa_required = True` applies from the first deployment. Unenrolled staff and superusers can sign in to verify their email and set up an authenticator, but cannot use administration or the rest of the application until setup is complete. They cannot turn off their required factor. Before deploying, the service owner and an independent administrator should verify mailbox access, recovery arrangements and support coverage. Have two administrators available to enroll, save recovery codes separately and verify sign-in one at a time. Record approval and date privately. Do not disable enforcement globally to recover one account.

If a device is lost, use an unused recovery code and contact support for supervised replacement of the lost factor. If no codes remain, suspend privileged access pending institutional identity checks via an independently established channel and approval by a second authorized reviewer. Email access or a password reset alone never authorizes factor removal. Use the institution's approved recovery process; if none exists, escalate rather than granting an exception. Revoke sessions and affected grants, notify the registered owner, supervise fresh enrollment and replacement codes, and verify sign-in before restoring privileges. Record the ticket, reviewers, timestamps and outcome privately, never factor material. Rehearse with synthetic accounts before rollout.

## Spin up server with docker
We work with a `.env` file to store mission critical information and setups. These need to be set to match your local environment. In addition, please revise `myocyte/dockerfiles/nginx/nginx.conf` to the settings needed for your specific setup.

Modify and rename the '.env.dummy'-file to `.env` in same path as the `docker-compose.yml` with configuration data on server

- `DJANGO_DEBUG=false`, `TESTING=false` and `USE_POSTGRES=true` for production. Swarm forces the first two. Use `.env.dummy` only for development and tests.
- `SECRET_KEY`: a unique, randomly generated Django signing key of at least 50 characters, stored outside source control.
- `ORCID_CLIENT_ID` and `ORCID_CLIENT_SECRET` to facilitate login via ORCID (see below for details)
- `ALLOWED_HOSTS`: comma-separated exact hostnames (no schemes or wildcards). Include the host used by the container health check.
- `CSRF_TRUSTED_ORIGINS`: only explicit HTTPS origins if cross-origin form submissions are needed. Set `SITE_URL` to the canonical HTTPS URL.
- `POSTGRES_HOST` IP address of dedicated Postgres server if available, otherwise postgres_for_django to use postgres included in docker compose (obviously, the postgres server can be taken out of the docker compose if an external server is used)
- `POSTGRES_PORT` Port of Postgres Server, usually 5432, also use 5432 for docker compose postgres
- `POSTGRES_USER` Postgres User, default 'postgres'
- `POSTGRES_PASSWORD` Password for user, needs to be set using psql (see below)
- `POSTGRES_DB` Database name for django to use, also postgres user needs to be granted permissions to said db (see below)
- `MINIO_ROOT_USER` MinIO *admin console* username (root/admin account).
- `MINIO_ROOT_PASSWORD` MinIO *admin console* password (root/admin account

Before deploying, verify that only the trusted reverse proxy can reach Gunicorn and that it replaces `X-Forwarded-Proto` with the original scheme. Verify HTTPS and certificate renewal before rollout. Production redirects HTTP to HTTPS and requires HTTPS for session and CSRF cookies. Django sets HSTS for one day on the application host and all its descendants. Confirm control of the child namespace and valid HTTPS on every web endpoint below it before rollout. After deployment, verify a single `Strict-Transport-Security: max-age=86400; includeSubDomains` response header. Only Django warning W021 is silenced because preloading requires separate approval.

The non-test container runs `python3 manage.py check --deploy --fail-level WARNING` before migrations. Run the same check with the intended release configuration before rollout; fix any errors or remaining warnings rather than bypassing it. For local HTTP development use Django's development server with `DJANGO_DEBUG=true`, not the production entrypoint.

### Browser errors and the optional shared static service

Django uses the standalone renderer in `myocyte/error_pages/` for browser errors
(400, 403, CSRF, 404 and 500). Test with `DEBUG=False` or use **Settings → Error
page previews** as staff. Explicit view responses, including API/MCP payloads,
are not rewritten. The renderer never reads the request, session or database.
Edit the copy in `__init__.py`, the layout in `page.html` and the inline artwork
in the SVG files there. From `myocyte/`, run `npm run build:errors` after a
Bootstrap or `scss/errors.scss` change and commit the CSS. `python -m error_pages
/tmp/tta-pages` exports identical standalone pages with no Django dependencies.

**Traefik v3 gateway pages — separate operator deployment.** Tagged builds
publish `ghcr.io/johannehouweling/toxtempassistant-errors` alongside Django.
The main deploy workflow does not touch this stack. On the Swarm manager, use
a checkout of the matching release containing this stack. Confirm the image
is readable by the cluster and that the stack name `tta-errors` is reserved
for this deployment. Do not also install the previous file-provider example.

Before activation confirm the shared `core` network, Swarm provider, `websecure`
entrypoint, `letsencrypt` resolver and `toxtempassistant` Traefik service match
`docker-stack.yml`. The more specific browser router does **not** inherit
router-level middleware: mirror any additional cluster access/header policies
on both routes before deploying. Leave entrypoint protections in place.

**GitHub Actions option:** configure `TGX1_KNOWN_HOSTS` in the `tgx1-server`
environment with the manager's independently verified public SSH known_hosts
line (matching `TGX1_IP_ADDRESS`). The manual **Deploy error pages** workflow
uses the existing deployment identity. Run from `main` with the published tag
and **apply unchecked** first. It checks the manifest, manager, network, app
labels and stack ownership, not dynamic file-provider routes or node pull access.
After the operator checks above, rerun with **apply checked** outside an app
rollout. This workflow is never triggered by ordinary releases.

**Alternatively**, deploy directly from the manager:

```bash
# From the release checkout on the manager; use the published tag, not latest.
export GIT_TAG="$(git describe --tags --exact-match --match 'v*')"
docker stack config -c myocyte/error_pages/stack.yml
docker stack deploy -c myocyte/error_pages/stack.yml tta-errors
docker stack services tta-errors
```

Expect two healthy replicas and no published port. The stack labels register
both routers via Swarm; no dynamic file edit or Traefik restart is required.
Only GET/HEAD HTML document navigations for the application host qualify.
API, MCP, export, download, file and AJAX requests stay on the original route.
Verify home, Django's own 404 and response headers after activation. In an
isolated rehearsal check 502–504 substitution and the priority-1 503 fallback
when the app router disappears. Do not stop production to test outages.

To refresh the design, redeploy this stack with the new versioned image.
To undo activation, `docker stack rm tta-errors` removes only this dedicated
stack and its routers; the original Django host router stays in place.

Other apps can mount their own read-only
`/srv/errors/<app>/` directories and use their own host rules and fixed query
paths. Never install a cluster-wide branded catch-all. The static server is for
trusted, public, self-contained HTML only (no request logs, secrets or scripts).

Verify normal 200/404 responses, status preservation during a simulated outage,
other hostnames, API/JSON and download traffic before rollout. To revert, remove
only the new dynamic routes and middleware before stopping the static service.
If Traefik, TLS or the cluster itself is unavailable, neither service can help.

### Local Compose setup

The easier way to spin up the server is by using our docker compose file, if you are using an external Postgres Server, it is best to remove the postgres portion and its network from the docker-file.
```bash
docker compose -f docker-compose.yml up
```

> **Note — BuildKit required.** The `djangoapp` image uses BuildKit-only
> features (cache mounts, `# syntax=` frontend pin) for faster rebuilds.
> BuildKit is the default in Docker 23.0+ / Compose v2. On older engines,
> enable it explicitly before running `docker compose build/up`:
>
> ```bash
> export DOCKER_BUILDKIT=1
> export COMPOSE_DOCKER_CLI_BUILD=1
> ```

### Azure AI Foundry — add a model

ToxTempAssistant serves models from Azure AI Foundry (Azure OpenAI, Mistral,
Anthropic, Moonshot/Kimi, etc.). Models are auto-discovered from the `.env` file at startup —
no code changes are required to add, remove, or retire a deployment.

#### Env-var convention

Each endpoint is numbered `E1`, `E2`, ... and carries three parts:

1. **Endpoint address + key** (once per endpoint):
   ```
   AZURE_E<n>_ENDPOINT=<base URL of the Azure resource>
   AZURE_E<n>_KEY=<API key>
   AZURE_E<n>_API_VERSION=<only for Azure OpenAI resources>
   ```
2. **Model deployment** (one triple per model on the endpoint):
   ```
   AZURE_E<n>_DEPLOY_<TAG>=<Azure deployment name>
   AZURE_E<n>_MODEL_<TAG>=<underlying model id>
   AZURE_E<n>_TAGS_<TAG>=<comma-separated key:value metadata>
   ```
3. **Metadata tags** are written as `key:value` pairs separated by commas. The
   following keys are recognised:

   | key | purpose | example |
   |---|---|---|
   | `tier` | Azure deployment tier | `regional` · `datazone` · `global` · `batch` |
   | `residency` | where data is actually processed | `eu` · `us` · `global` |
   | `provider` | who built the model | `openai` · `anthropic` · `mistral` · `moonshot` |
   | `direct-from-azure` | `true` = Microsoft-operated; `false` = third-party MaaS | `true` · `false` |
   | `version` | model version string | `2024-07-18` |
   | `api` | wire protocol | `openai` · `azure-openai` · `anthropic` · `foundry` |
   | `retirement-date` | ISO date when Azure deprecates the deployment | `2026-10-01` |
   | `default` | marks the bootstrap default used when no admin choice exists | `true` |

   The admin UI at `/admin/toxtempass/llmconfig/` uses these tags to render
   privacy badges, retirement warnings, and health-check results.

#### Picking the right `api:` tag

Azure Foundry serves different model families at different URL shapes:

| URL shape you see in the Azure portal | `api:` value |
|---|---|
| `…services.ai.azure.com/openai/v1/` | `openai` |
| `…cognitiveservices.azure.com/openai/deployments/<dep>/…?api-version=…` | `azure-openai` (needs `AZURE_E<n>_API_VERSION`) |
| `…services.ai.azure.com/models/chat/completions?api-version=…` | `openai` (OpenAI-compatible passthrough; the `?api-version=…` goes in the endpoint URL) |
| `…services.ai.azure.com/anthropic/…` | `anthropic` (strip the trailing `/v1/messages`) |

#### Example: add Azure OpenAI `gpt-4o-mini`

From Azure OpenAI Studio → Deployments → your deployment, copy the endpoint URL:

```
https://toxtempass-foundry.cognitiveservices.azure.com/openai/deployments/gpt-4o-mini/chat/completions?api-version=2025-01-01-preview
```

Then in `.env`:

```
AZURE_E1_ENDPOINT=https://toxtempass-foundry.cognitiveservices.azure.com/
AZURE_E1_API_VERSION=2025-01-01-preview
AZURE_E1_KEY=<your-key>

AZURE_E1_DEPLOY_GPT4OMINI=gpt-4o-mini
AZURE_E1_MODEL_GPT4OMINI=gpt-4o-mini
AZURE_E1_TAGS_GPT4OMINI=tier:datazone,residency:eu,provider:openai,direct-from-azure:true,version:2024-07-18,api:azure-openai,retirement-date:2026-10-01,default:true
```

`default:true` makes this deployment the fallback the app boots with when no
`LLMConfig` DB row exists yet (e.g. fresh deploys and CI). If more than one
model carries `default:true`, the first one wins and a warning is logged.

#### Verifying the wiring

The `test_llm_endpoints` management command pings every discovered deployment
with a trivial prompt and reports latency / errors. Add `--save` to persist the
results to `LLMConfig.last_health_check` so they show up in the admin panel.

```bash
docker compose exec djangoapp python manage.py test_llm_endpoints
docker compose exec djangoapp python manage.py test_llm_endpoints --only GPT4OMINI
docker compose exec djangoapp python manage.py test_llm_endpoints --save
```

The admin panel at `/admin/toxtempass/llmconfig/` also has a **Run health check
now** button that triggers the same checks synchronously and renders results in
a table alongside the data-handling (privacy) badges.

#### Removing / retiring a model

- **Soft retire**: add `retirement-date:YYYY-MM-DD` to the tag list. The admin
  table shows a countdown (⏳) when within 30 days, then marks the row greyed
  out and unselectable (☠️) once the date has passed. The model is also hidden
  from the user-facing picker automatically.
- **Hard remove**: delete the three `AZURE_E<n>_DEPLOY_<TAG>` /
  `AZURE_E<n>_MODEL_<TAG>` / `AZURE_E<n>_TAGS_<TAG>` lines from `.env` and
  restart the container.

### Get ORCID iD credentials
To obtain ORCID iD and secret perform the following steps:
- login to personal or institutional orcid
- then click on user-settings -> Developper Tools 
- Confirm Terms of Servicen and click 'Register for your ORCID Public API credentials'
- Fill in Application Name, Application URL, Application Description and Redirect URIs
- Application Name: ToxTempAssistant
- Application URL: URL e.g. https://toxtempass.mainlvldomain.nl
- Application Description (suggestion): ToxTemp, "an annotated toxicity test method template was developed (i) to fulfill all requirements of GD211, (ii) to guide the user concerning the types of answers and detail of information required, (iii) >to include acceptance criteria for test elements, and (iv) to define the cells sufficiently and transparently." (doi.org/10.14573/altex.1909271)
- Redirect URI: URL/orcid/callback/ e.g. https://toxtempass.mailvldomain.nl/orcid/callback/
   
### Create Certificate
Required for orcid login and general privacy considerations, it is advised to setup https. To this end a certificate is required. Create a Certificate Signing Request and send it to Certifying Authority, your institution should have someone. 
See this article, which also has some details on making the certificiate work with nginx: https://www.digitalocean.com/community/tutorials/how-to-create-a-self-signed-ssl-certificate-for-nginx-in-ubuntu-20-04-1

### Storage architecture

The app uses two storage tiers:

| Tier | What goes here | Backed up? |
|------|---------------|------------|
| **MinIO (S3)** | User-uploaded files (PDFs, images, DOCX, etc.) stored as `FileAsset` objects — **persistent** | Yes — via `backup.sh` MinIO mirror |
| **Temp directory** | Export artefacts generated on-the-fly (PDF, DOCX, JSON, …) — **ephemeral**, served from memory and discarded after each request | No — nothing to back up |

There is **no Django media folder**. `MEDIA_ROOT`/`MEDIA_URL` are not defined. All persistent uploads must go through `FileAsset` and `store_files_to_storage()` in `filehandling.py`.

### MinIO setup
MinIO provides local S3-compatible object storage for the app.

- Set `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` in `.env` for the MinIO admin account.
- Set `MINIO_DJANGO_USER` and `MINIO_DJANGO_PASSWORD` in `.env` for the application access keys.
- Start the stack with `docker compose -f docker-compose.yml up` and open the MinIO console at `http://127.0.0.1:9001`.
- Log in with the root credentials, create a user for Django with the access keys above, and create the bucket(s) needed by your deployment.
- The MinIO API is available inside the Docker network on port `9000`; only the console is exposed to the host.

## Backup architecture

ToxTempAssistant ships a `backup` Docker Compose service that automatically backs up both the Postgres database and MinIO object storage on a configurable cron schedule. Backups are written to a directory on the host machine and older ones are pruned automatically.

### How it works

```
┌──────────────────────────────────────────────┐
│  backup service (alpine + supercronic)        │
│                                               │
│  entrypoint.sh                                │
│    └─ installs cron job (BACKUP_SCHEDULE)     │
│         └─ runs backup.sh on schedule         │
│              ├─ pg_dump → gzip → .sql.gz      │
│              └─ mc mirror → MinIO objects     │
└──────────────────────────────────────────────┘
         │ bind-mounted
         ▼
   ./backups/<YYYY-MM-DD_HHMMSS>/
     ├── postgres_<db>.sql.gz   (logical Postgres dump)
     ├── minio/                 (object-level MinIO mirror)
     │     └── <bucket>/…
     ├── manifest.txt           (run metadata)
     └── files.txt              (directory listing)
```

The `backup` service:

1. Reads your `.env` at startup (mounted read-only at `/work/.env`).
2. Installs a `supercronic` cron job using `BACKUP_SCHEDULE`.
3. On each run, `backup.sh`:
   - Executes `pg_dump` inside the running Postgres container and pipes the output through `gzip`.
   - Spawns a short-lived `minio/mc` container on the same Docker network to mirror all buckets (or a specific bucket) into the backup directory.
   - Writes a `manifest.txt` (timestamp, services, config values) and a `files.txt` (directory listing).
   - Deletes timestamped backup directories older than `BACKUP_RETENTION_DAYS`.

### Enabling the backup service

The `backup` service is part of the `prod` profile and starts automatically when you bring up the production stack:

```bash
docker compose -f docker-compose.yml --profile prod up -d
```

The `backup` service requires the Docker socket and the host `.env` to be mounted (see `docker-compose.yml`). No additional setup is needed — the service discovers all Postgres and MinIO settings from the same `.env` file used by the rest of the stack.

### `.env` configuration reference

The backup system re-uses existing Postgres and MinIO keys from `.env` — no additional entries are required for a basic setup. The optional keys below let you tune the behaviour.

#### Required (already set for the main stack)

| Variable | Description |
|---|---|
| `POSTGRES_USER` | Postgres superuser used by `pg_dump` |
| `POSTGRES_PASSWORD` | Password for that user |
| `POSTGRES_DB` | Database name to dump |
| `POSTGRES_HOST` | Docker Compose service name for Postgres (e.g. `postgres_for_django`) |
| `AWS_S3_ENDPOINT_URL` | MinIO endpoint **using the service name as host** (e.g. `http://minio:9000`) |
| `MINIO_ROOT_USER` | MinIO root / admin username |
| `MINIO_ROOT_PASSWORD` | MinIO root / admin password |

#### Optional backup-specific keys

| Variable | Default | Description |
|---|---|---|
| `BACKUP_ROOT` | `backups` (next to `backup.sh`) | Host-side directory where timestamped backup folders are written. A relative path is resolved relative to the directory that contains `backup.sh` (i.e. the repo root). An absolute path is used as-is. |
| `BACKUP_RETENTION_DAYS` | `14` | Timestamped backup directories older than this many days are deleted at the end of each run. |
| `MINIO_BUCKET` | *(empty — all buckets)* | Set to a single bucket name to limit MinIO mirroring to that bucket only. Leave empty to mirror all buckets. |

#### Setting the backup schedule (`BACKUP_SCHEDULE`)

`BACKUP_SCHEDULE` is a standard cron expression consumed by the `backup` container's `entrypoint.sh`. The default is `0 2 * * *` (every day at 02:00 local time).

Set it via the `environment` section in `docker-compose.yml` or by exporting it before bringing up the stack:

```yaml
# docker-compose.yml  (backup service, environment block)
environment:
  TZ: Europe/Amsterdam       # affects cron schedule interpretation
  BACKUP_SCHEDULE: "0 2 * * *"   # daily at 02:00 Amsterdam time
  BACKUP_CMD: "/work/backup.sh"
  CRON_LOG: "/logs/backup-cron.log"
```

Common schedule expressions:

| Expression | Meaning |
|---|---|
| `0 2 * * *` | Every day at 02:00 *(default)* |
| `0 */6 * * *` | Every 6 hours |
| `0 2 * * 0` | Every Sunday at 02:00 |
| `0 2 1 * *` | First day of every month at 02:00 |

> **Note — timezone:** `supercronic` uses the container's system clock. Set the `TZ` environment variable on the `backup` service to ensure the schedule fires at the intended wall-clock time (e.g. `TZ: Europe/Amsterdam` as shown in the example `docker-compose.yml` above).

### Backup directory layout

Each run creates a new subdirectory under `BACKUP_ROOT` named with a local-time timestamp (influenced by the container's `TZ` setting):

```
backups/
└── 2026-05-01_020001/
    ├── postgres_toxtempass.sql.gz   ← gzip-compressed logical Postgres dump
    ├── minio/
    │   └── toxtemp/                 ← mirrored MinIO bucket contents
    │       └── <object-key> …
    ├── manifest.txt                 ← run metadata (timestamp, services, config)
    └── files.txt                    ← directory listing of this backup
```

Backup directories that are older than `BACKUP_RETENTION_DAYS` days and whose names match the `YYYY-MM-DD_HHMMSS` pattern are deleted automatically at the end of each run. Directories with other names are never touched.

### Running a manual backup

To trigger a backup immediately without waiting for the next scheduled run:

```bash
# From the repo root (requires a running prod stack)
bash backup.sh
```

Or, if you want to run it inside the backup container:

```bash
docker compose exec backup /work/backup.sh
```

### Restore procedures

#### Restore Postgres

```bash
# Replace <STAMP>, <POSTGRES_DB>, <POSTGRES_USER>, and <POSTGRES_HOST> with your values
gunzip -c backups/<STAMP>/postgres_<POSTGRES_DB>.sql.gz \
  | docker compose exec -T <POSTGRES_HOST> psql -U <POSTGRES_USER> <POSTGRES_DB>
```

For example:

```bash
gunzip -c backups/2026-05-01_020001/postgres_toxtempass.sql.gz \
  | docker compose exec -T postgres_for_django psql -U postgres toxtempass
```

> **Warning:** This replaces the contents of the live database. Stop or fence off the Django app before restoring to avoid write conflicts.

#### Restore MinIO

Mirror the backup back to MinIO by setting the `mc` alias and performing the mirror in a single container invocation. Replace `<MINIO_ROOT_USER>`, `<MINIO_ROOT_PASSWORD>`, and `<STAMP>` with your actual values:

```bash
# Restore all buckets
docker run --rm \
  --network toxtempass_data_network \
  -v "$(pwd)/backups/<STAMP>/minio":/backup:ro \
  -e MINIO_USER=<MINIO_ROOT_USER> \
  -e MINIO_PASS=<MINIO_ROOT_PASSWORD> \
  --entrypoint /bin/sh \
  ghcr.io/johannehouweling/toxtempassistant-minio-init:latest \
  -lc '
    mc alias set local http://minio:9000 "$MINIO_USER" "$MINIO_PASS" >/dev/null
    mc mirror --overwrite /backup local/
  '

# Restore a single bucket
docker run --rm \
  --network toxtempass_data_network \
  -v "$(pwd)/backups/<STAMP>/minio/<bucket>":/backup:ro \
  -e MINIO_USER=<MINIO_ROOT_USER> \
  -e MINIO_PASS=<MINIO_ROOT_PASSWORD> \
  --entrypoint /bin/sh \
  ghcr.io/johannehouweling/toxtempassistant-minio-init:latest \
  -lc '
    mc alias set local http://minio:9000 "$MINIO_USER" "$MINIO_PASS" >/dev/null
    mc mirror --overwrite /backup local/<bucket>
  '
```

#### Verify a backup (without restoring)

```bash
# List Postgres dump tables
gunzip -c backups/<STAMP>/postgres_<DB>.sql.gz | grep -E '^(CREATE TABLE|COPY )'

# List MinIO backup objects
ls -lR backups/<STAMP>/minio/
```

## Production deployment

The app runs on Docker Swarm on the VHP4Safety Strato cluster (`tgx1`/`tgx2`), with Traefik for ingress + Let's Encrypt and GlusterFS for shared storage. `https://toxtempassistant.vhp4safety.nl` has pointed there since the cutover on 2026-11-30. The former single-host `docker compose` server (`vhp-1`, `81.169.225.178`) is stopped and keeps its data for a rollback until it is decommissioned.

For everything generic about the cluster — connecting via `ssh tgx1`/`ssh tgx2`, the `/mnt/gluster/docker/<service>/{data,config}/` convention, Traefik label patterns, the HiDrive backup-mirror cron, etc. — see the cluster docs at `/mnt/gluster/documentation/` (read on any swarm node):

- `README.md` — cluster topology, server inventory, quick links
- `operations/developer-workflow.md` — connecting, storage tiers, deploy patterns
- `operations/publishing-container-images.md` — registry conventions
- `operations/backup-strategy.md` + `operations/cronjobs.md` — `/mnt/gluster/backups/` → HiDrive sync
- `architecture/storage-strategy.md` and `architecture/tls-ha-architecture.md`
- `services/toxtempassistant.md` — service-registry entry for this app

The rollback steps and the remaining post-cutover cleanup are tracked in [issue #117](https://github.com/johannehouweling/ToxTempAssistant/issues/117).

### Service layout (stack `toxtempass`)

Five services across `docker-compose.yml` (single-host base) and `docker-stack.yml` (Swarm overlay):

| Service | Image | Replicas | Notes |
| --- | --- | --- | --- |
| `djangoapp` | `ghcr.io/johannehouweling/toxtempassistant:vX.Y.Z` | 1 | Gunicorn :8000, Traefik-exposed |
| `postgres_for_django` | `postgres:17-alpine` | 1 | Stateful — single replica on gluster; failover requires storage and fencing safeguards |
| `minio` | `ghcr.io/johannehouweling/toxtempassistant-minio:vX.Y.Z` | 1 | Single-node FS mode; built from source (MinIO stopped publishing images) |
| `minio_init` | `ghcr.io/johannehouweling/toxtempassistant-minio-init:vX.Y.Z` | 1 one-shot | Initializes bucket / user / policy, then exits; nonzero exits are retried |
| `backup` | `ghcr.io/johannehouweling/toxtempassistant-backup:vX.Y.Z` | 1 | Supercronic; writes to `/mnt/gluster/backups/toxtempassistant/` (cluster cron mirrors that to HiDrive) |

`docker-stack.yml` keeps every service on the nodes labelled
`gluster.brick=true`, which hold a copy of the stored data. It also keeps
`djangoapp` off one of them, because the mail relay does not accept mail from
it; before another node gets the label, make sure the relay accepts its mail.
Redeploying an older release, whose `docker-stack.yml` lacks these rules, drops
them.

`minio_init` is an ordinary replicated Swarm service with an explicit
`on-failure` restart policy. A successful task exits and should remain
`Complete`, so `0/1` running in `docker service ls` is expected. Check its
history and output with `docker service ps --no-trunc toxtempass_minio_init`
and `docker service logs toxtempass_minio_init`. To rerun initialization after
resetting MinIO or when a deployment did not change the service spec, use
`docker service update --force toxtempass_minio_init` on a manager. Update
failure action is `continue` because Swarm can treat a quick successful exit
as an early termination; an update completing therefore does not prove init
succeeded. The init script also suppresses errors for its bucket, user and
policy commands, so a successful exit alone does not prove initialization
succeeded; verify the bucket, user and policy separately.

### Stateful service safety

Postgres and MinIO use Swarm's **replicated** mode with one desired task each
across the entire swarm, not one per node. Normal updates and rollbacks stop the
old task before starting its replacement. Do not scale either service above one:
Postgres is not configured for replication, and MinIO runs in standalone mode.
These settings apply on the next stack deployment; manual service updates can
change the live configuration.

The named volumes use Docker's `local` driver with bind paths under
`/mnt/gluster`. The driver itself does not share or replicate data: every
eligible node must have the **same GlusterFS** mounted and healthy at that
path. A missing mount could expose an empty local directory instead. Verify
the mount on every eligible node before deployment and after failures; use a
cluster-level mount check or placement policy to prevent scheduling on nodes
without it. Verify GlusterFS durability, locking and partition behavior for
both workloads with the cluster administrators; the configuration alone does
not establish that it is safe for database or object-store data.

One desired task and `stop-first` do **not** fence a disconnected node. If an
old task can still write while Swarm starts a replacement elsewhere, concurrent
writers can corrupt data or diverge across a storage partition. Before allowing
failover, establish and test a fencing procedure that prevents the old node from
writing, as well as GlusterFS quorum and recovery behavior. If that cannot be
guaranteed, prefer manual recovery with the old node fenced over automatic
failover. Keep tested backups; shared storage is not a backup.

The current stack permits automatic rescheduling among the labelled nodes; it
does not enforce these safeguards. As an interim availability trade-off, an operator
can constrain each service to one verified node (for example,
`docker service update --constraint-add 'node.hostname==<verified-node>'
toxtempass_postgres_for_django`, and likewise for `toxtempass_minio`). Verify
the hostname and mount first. This prevents cross-node rescheduling but is not
fencing; a failed node will leave the service unavailable, and a stack deploy
can overwrite manual constraints. Coordinate a durable placement policy with
the cluster administrators rather than relying on an ad-hoc update.

During recovery, suspend automatic and manual deployments: a stack deploy
reapplies `replicas: 1` and can restart a service scaled to zero. Confirm all
old writers are stopped or fenced and storage is healthy before restarting or
touching data. A manager's desired state alone is not proof of this.

On a swarm manager, inspect the live services (a rendered file alone does not
prove what is running):

```bash
docker service ls --filter name=toxtempass_
docker service inspect toxtempass_postgres_for_django toxtempass_minio \
  --format '{{.Spec.Name}} mode={{json .Spec.Mode}} update={{json .Spec.UpdateConfig}} rollback={{json .Spec.RollbackConfig}}'
docker service ps --no-trunc toxtempass_postgres_for_django
docker service ps --no-trunc toxtempass_minio
# On every eligible node, confirm the source and filesystem are the expected Gluster mount:
findmnt -T /mnt/gluster -o TARGET,SOURCE,FSTYPE,OPTIONS
```

Expect `replicated` with `Replicas:1` and one running task for each service;
`service ps` also shows historical tasks. Check the nodes themselves when
investigating a partition, since manager task state cannot prove that an
unreachable node has stopped writing. Check volume driver options on the node
running each task with `docker volume inspect toxtempass_db_data` or
`docker volume inspect toxtempass_minio_blob_data`.

### App-specific paths on gluster

```
/mnt/gluster/docker/toxtempassistant/
├── data/
│   ├── db_data/              # postgres /var/lib/postgresql/data
│   ├── minio_blob_data/      # minio /data
│   └── myocyte/
│       ├── logs/             # gunicorn-*.log + backup-cron.log
│       └── static/           # collected static
└── config/
    └── .env                  # mode 600, owned by jhouweling

/mnt/gluster/backups/toxtempassistant/   # postgres dumps + minio mirrors
```

### CI/CD chain

A push to `main` self-drives the full release chain:

```
git push (feat:/fix:)
  └─ CI                       → pytest in djangoapp container
       └─ release.yml          → semantic-release tags vX.Y.Z (PAT-credentialed push)
            └─ tag push triggers publish-image.yml
                 ├─ matrix builds 3 images (djangoapp + backup + minio_init)
                 └─ release job creates GitHub Release (gates deploy)
                      └─ release-published triggers deploy.yml
                           └─ deploy-swarm  → SSH to tgx1, render with `compose config |
                                              python-strip-profiles | docker stack deploy`
```

Workflow files:

- `.github/workflows/ci.yml` — tests; skips on bot-commits and on workflow-only/markdown-only pushes
- `.github/workflows/release.yml` — `semantic-release version`; uses PAT so tag pushes trigger downstream workflows
- `.github/workflows/publish-image.yml` — matrix builds + GH Release (gates deploy)
- `.github/workflows/deploy.yml` — `deploy-swarm` (release **and** workflow_dispatch). It waits for the djangoapp task to report `healthy` (via the in-container `HEALTHCHECK` defined in `docker-compose.yml`, which curls gunicorn end-to-end) before being marked successful.

### `workflow_dispatch` for ad-hoc swarm deploys

Repo → Actions → **Deploy** → Run workflow → branch `main` → tag input = an existing release tag. Use this to:

- Re-deploy after editing `.env` on gluster (env edits don't auto-trigger redeploy)
- Smoke-test deploy.yml changes without cutting a real release
- Recover from a transient failure

### App-specific configuration values

- **GitHub `tgx1-server` environment**: vars `TGX1_IP_ADDRESS`/`TGX1_USERNAME`, secret `TGX1_DEPLOY_KEY` (private key whose pubkey is in `/mnt/gluster/ssh-keys/jhouweling/authorized_keys`).
- **Repo-level `PA_TOKEN`** secret — Personal Access Token with `repo` scope. Used by `release.yml` to push tags so downstream workflows fire.

### Cluster prep (one-time)

```bash
mkdir -p /mnt/gluster/docker/toxtempassistant/data/{db_data,minio_blob_data}
mkdir -p /mnt/gluster/docker/toxtempassistant/data/myocyte/{logs,static}
mkdir -p /mnt/gluster/docker/toxtempassistant/config
mkdir -p /mnt/gluster/backups/toxtempassistant
```

`.env` lives at `/mnt/gluster/docker/toxtempassistant/config/.env` (mode 600). Pipe legacy's `.env` straight onto gluster (legacy can't reach tgx1 directly — laptop relay):

```bash
ssh vhp-1 'cat ~/ToxTempAssistant/.env' | \
  ssh tgx1 'cat > /mnt/gluster/docker/toxtempassistant/config/.env && chmod 600 /mnt/gluster/docker/toxtempassistant/config/.env'
```

### Data hydration (legacy → swarm)

Run on a fresh swarm where postgres is empty. Three steps.

**1. Pull the most recent legacy backup tarball through your laptop to tgx1:**

```bash
TS=$(ssh vhp-1 'ls -t ~/ToxTempAssistant/backups | head -1')
ssh vhp-1 "cd ~/ToxTempAssistant/backups/$TS && tar c ." | \
  ssh tgx1 "mkdir -p /tmp/restore/$TS && cd /tmp/restore/$TS && tar x"
```

**2. Restore minio objects via mc mirror.** On tgx1 write the helper, then run it:

```bash
cat > /tmp/mirror.sh << 'EOF'
set -e
mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc mirror --overwrite --preserve /source/"$BUCKET"/ local/"$BUCKET"/
mc ls local/"$BUCKET" | head
EOF

TS=$(ls -t /tmp/restore | head -1)
set -a; source /mnt/gluster/docker/toxtempassistant/config/.env; set +a
docker run --rm --network toxtempass_data_network -v /tmp/restore/$TS/minio:/source:ro -v /tmp/mirror.sh:/mirror.sh:ro -e MINIO_ROOT_USER -e MINIO_ROOT_PASSWORD -e BUCKET=$AWS_STORAGE_BUCKET_NAME --entrypoint sh ghcr.io/johannehouweling/toxtempassistant-minio-init:latest /mirror.sh
```

**3. Restore postgres dump:**

```bash
TS=$(ls -t /tmp/restore | head -1)
set -a; source /mnt/gluster/docker/toxtempassistant/config/.env; set +a
gunzip -c /tmp/restore/$TS/postgres_*.sql.gz | docker run --rm -i --network toxtempass_db_network -e PGPASSWORD="$POSTGRES_PASSWORD" postgres:17-alpine psql -h postgres_for_django -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

**Resetting state when creds drift:** postgres / minio only read root credentials on first init. If `.env` changes after the data dirs are populated, auth fails. Prefer changing credentials in the running service instead of wiping data. The following is destructive: only use it for an intentional reinitialization with a verified backup and restore plan. Suspend deployments and ensure all writers are stopped or fenced as described above before wiping:

```bash
docker service scale toxtempass_postgres_for_django=0
docker run --rm -v /mnt/gluster/docker/toxtempassistant/data/db_data:/dest busybox sh -c 'rm -rf /dest/* /dest/.[!.]*'
docker service scale toxtempass_postgres_for_django=1
# Same pattern for toxtempass_minio + minio_blob_data; force-update minio_init after.
```

### Operations

**Bouncing for env changes** — `.env` edits don't auto-redeploy. Trigger via **GitHub UI** → Actions → Deploy → Run workflow → tag input → Run. (Avoid `docker service update --force` for env changes — it doesn't re-render the spec from `.env`.)

**Smoke-testing without DNS** — from your laptop:

```bash
sudo sh -c 'echo "81.169.246.233 toxtempassistant.vhp4safety.nl" >> /etc/hosts'
# Visit https://toxtempassistant.vhp4safety.nl, accept the self-signed cert.
# Don't forget to remove the override afterwards.
```

To bypass Traefik and hit djangoapp directly over the overlay (debugging):

```bash
docker run --rm --network core busybox wget -qO- http://djangoapp:8000/ | head
```

**Manually triggering a backup** (cron default is `0 2 * * *` Europe/Amsterdam):

```bash
docker exec $(docker ps -q -f label=com.docker.swarm.service.name=toxtempass_backup | head -1) /usr/local/bin/backup.sh
```

Run on the node where backup landed — `docker service ps toxtempass_backup --no-trunc` shows which node. Output goes to `/mnt/gluster/backups/toxtempassistant/<timestamp>/`.

Cron stdout/stderr at `/mnt/gluster/docker/toxtempassistant/data/myocyte/logs/backup-cron.log`.

**Scaling** — only `djangoapp` is safe to scale beyond 1; `postgres_for_django`, `minio`, and `backup` must stay singleton.

```bash
docker service scale toxtempass_djangoapp=3
```

### Known caveats

- **GlusterFS and partitions** — do not restart a stateful service after a partition merely by scaling down and up. Follow the fencing and storage checks in Stateful service safety first.
- **Compose-vs-stack-deploy compatibility layer** — the `compose config | python-strip-profiles | stack deploy` pipeline papers over schema differences. Intentionally temporary; to be removed now that the cutover is done (see [issue #117](https://github.com/johannehouweling/ToxTempAssistant/issues/117)).

## Workspaces and data ownership

Workspaces let you collaborate with other users by sharing Investigations with
them. It is important to understand how ownership and access work before using
workspaces, so you do not inadvertently lose access to work you have created.

### Investigations define the ownership boundary

Every piece of work in ToxTempAssistant lives inside an **Investigation**.
Ownership of an Investigation never changes — the user who created it remains
the owner regardless of whether the Investigation is shared into a workspace.
When you add your own Investigation to a workspace, ownership stays with you —
no other user can share your Investigation into a workspace on your behalf.

### Studies and Assays: creator ≠ owner of the Investigation

When you are a workspace member and you create a Study or Assay inside
**someone else's** Investigation, you are the *creator* of that Study/Assay
(recorded in its `created_by` field), but the Investigation continues to
belong to its original owner. Your access to that work is granted **through
the workspace** — it is not a direct ownership right.

> [!IMPORTANT]
> If the workspace is dissolved (deleted), you will lose access
> to any Studies and Assays you created inside an Investigation you do not own.
> The Investigation is the root that defines who may access the data inside it.
> Before accepting an invitation to a shared workspace, make sure you understand
> that work you create inside another user's Investigation may become
> inaccessible to you if the workspace is later removed.

### What happens when a workspace is deleted

When a workspace is deleted:

1. All `WorkspaceMember` and shared-Investigation links for that workspace are
   removed.
2. Every workspace member (including the workspace owner) loses their
   `view_investigation` permission on every Investigation that was shared
   exclusively through this workspace.
   - Exception: if you **own** the Investigation (you created it), your access
     is never removed — it is a baseline permission attached to ownership.
   - Exception: if the same Investigation is also shared through a **different
     workspace** you belong to, your access is preserved.
3. Once a member loses access to an Investigation, they also lose access to all
   Studies and Assays inside it — including Studies/Assays they created
   themselves.

### Summary

| Scenario | After workspace deletion |
|---|---|
| You own the Investigation | ✅ Full access retained |
| You are a member, but the same Investigation is in another workspace you belong to | ✅ Access retained via the other workspace |
| You are a member and this was the only workspace sharing that Investigation | ❌ Access lost |
| You created a Study/Assay inside someone else's Investigation | ❌ Access lost if the workspace is dissolved and you are not the Investigation owner |

## License
This project is licensed under the GNU Affero General Public License, see the LICENSE file for details.

## Maintainer
- Jente Houweling | firstname.lastname@rivm.nl
- Matthias Arras | firstname.lastname@gmail.com

## How to cite
Houweling, J. M., Arras, M. M. L., Willighagen, E. L., Jennen, D. G. J., Evelo, C. T., & Kienhuis, A. S. (2026). ToxTempAssistant: using large language models to standardise cell-based toxicological test method descriptions. Evidence-Based Toxicology, 4(1). https://doi.org/10.1080/2833373X.2026.2638036
  
## References
[1]: Krebs, Alice, et al. "Template for the description of cell-based toxicological test methods to allow evaluation and regulatory use of the data." ALTEX-Alternatives to animal experimentation 36.4 (2019): 682-699. https://dx.doi.org/10.14573/altex.1909271

## Contribute

We welcome contributions! Here is how to get started and what our expectations are for contributors.

### Poetry for Dependency Management

This project uses [Poetry](https://python-poetry.org/) as the package manager.

- To install Poetry, run:
  ```
  conda install -c conda-forge pipx
  pipx ensurepath
  pipx install poetry
  ```

- To update dependencies and the lock file inside your virtual environment, run:
  ```
  poetry update
  ```

- No need to run `pip install -r requirements.txt`; Poetry manages dependencies and the lock file automatically.

### Running Tests with Pytest

We use [pytest](https://docs.pytest.org/en/stable/) along with `factory_boy`, `Faker`, and ephemeral database settings for testing.

- To run tests locally, navigate to the django `ROOT` (where `manage.py` is located), then:

  On Unix:
  ```shell
  cd myocyte
  export DJANGO_SETTINGS_MODULE=myocyte.settings  
  poetry run pytest
  ```

  On PowerShell:
  ```powershell
  cd myocyte
  $env:DJANGO_SETTINGS_MODULE="myocyte.settings"
  poetry run pytest
  ```
  (alternatively use `DJANGO_SETTINGS_MODULE=myocyte.myocyte.settings` if you run from project root, where `pyproject.toml` is).

- Tests are automatically run in GitHub Actions CI inside Docker to mirror production conditions as closely as possible.

- Only if all tests pass will we be able to proceed to include the PR.

### Ruff for Linting

We use [Ruff](https://github.com/charliermarsh/ruff) as the linter to keep the codebase consistent and clean.

- Run Ruff locally using Poetry or directly, for example:
  ```
  poetry run ruff check .
  ```

- You can automatically fix many linting issues by running:
  ```
  poetry run ruff check . --fix
  ```

### Conventional Commits

We follow the [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) specification.

- Please format your commit messages accordingly to maintain readable and automated changelog generation.

- Example commit messages:
  - `feat: add new toxicity test endpoint`
  - `fix: correct calculation error in data normalization`
  - `docs: update README with contribution instructions`

### Git Pre-Commit Hooks

To help maintain code quality, we provide Git pre-commit hooks.

- Install the hooks by running:
  ```
  pip install pre-commit
  pre-commit install
  ```

- These hooks will automatically run Ruff and check your commit messages before allowing commits.

### Pull Requests (PRs)

- We encourage you to create Pull Requests for your contributions.

- On each PR, GitHub Actions will automatically run our CI workflow (`.github/workflows/ci.yml`) which builds the Docker image and runs the test suite.

- All tests must pass before the PR can be merged.

- Please include tests with any new features or bug fixes you contribute.

Thank you for helping make this project better!
