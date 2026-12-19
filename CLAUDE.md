# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

ToxTempAssistant is a Django 6 web application that uses LLMs to help users draft annotated toxicity test method templates ("ToxTemp", per ALTEX 36.4 (2019), GD211). Users upload assay-related documents (PDFs, images, DOCX, etc.); the LLM extracts answers to a structured questionnaire (Section → Subsection → Question → Answer), which the user then edits, accepts, and exports.

Dependencies are managed with Poetry; the project ships as a Docker Compose stack (Django + Postgres + MinIO + nginx + a backup scheduler).

## Repository layout

```
myocyte/                  ← Django project root (`manage.py` lives here)
  myocyte/                ← Django settings package (settings.py, urls.py, wsgi.py)
  toxtempass/             ← The single Django app — most application code
    models.py             ← Person/Investigation/Study/Assay/Question/Answer/Workspace/LLMConfig
    views.py              ← All HTTP endpoints (function- + class-based)
    llm.py                ← LLM client resolution (Azure / OpenAI / Anthropic)
    azure_registry.py     ← Auto-discovery of AZURE_E*_* env vars at startup
    filehandling.py       ← Upload validation + text/image extraction (pypdf, unstructured, OCR)
    export.py             ← Pandoc-based export to PDF/DOCX/HTML/MD/XML/JSON
    rocrate.py            ← The RO-Crate export (ro-crate-py), built from the same document
    tasks.py              ← django-q2 async task wrappers (emails, etc.)
    signals.py            ← post_save (seed demo assay), post_delete (S3 object cleanup)
    demo.py               ← Seeds a read-only demo assay for new users
    evaluation/           ← Evaluation harness (positive_control, negative_control, real_world_files)
    management/commands/  ← `init_db`, `run_evals`, `test_llm_endpoints`
    tests/                ← Pytest test suite
    prompts/blocks/       ← LLM prompt fragments
    templates/toxtempass/ ← Django templates
  dockerfiles/            ← Per-service Dockerfiles (djangoapp, nginx, minio, backup-scheduler)
  django_startup.sh       ← Container entrypoint: waits for postgres, migrates, collectstatic, qcluster
docker-compose.yml        ← Profiles: `prod` and `test`
.env.dummy                ← Template; copy to `.env` and fill in
ToxTemp_v1.json           ← Question hierarchy seed (loaded via `/init/<label>` route or `init_db` cmd)
```

## Common commands

All commands assume Poetry is installed (`pipx install poetry`).

**Run tests** (must set `DJANGO_SETTINGS_MODULE` and run from `myocyte/`):
```bash
cd myocyte
DJANGO_SETTINGS_MODULE=myocyte.settings poetry run pytest
```

Run a single test file or test:
```bash
DJANGO_SETTINGS_MODULE=myocyte.settings PYTHONPATH=myocyte poetry run pytest myocyte/toxtempass/tests/test_workspace.py -v
DJANGO_SETTINGS_MODULE=myocyte.settings PYTHONPATH=myocyte poetry run pytest myocyte/toxtempass/tests/test_workspace.py::TestWorkspaceMemberAccess -v
```

Note: `pyproject.toml` declares `DJANGO_SETTINGS_MODULE = "toxtempass.myocyte.settings"` for running from the repo root; running from `myocyte/` requires `myocyte.settings`. CI runs tests inside the Docker image with `myocyte.settings`.

**Lint / format**:
```bash
poetry run ruff check .
poetry run ruff check . --fix
```
Ruff config is in `pyproject.toml`: line length 90, target py310, selects `E,F,W,T,ANN,D,DJ,I,S`. Migrations and `*/validation/*` are excluded; tests skip `S/D/ANN`.

**Pre-commit hooks** (ruff, commitizen on `commit-msg`, detect-secrets against `.secrets.baseline`):
```bash
pre-commit install
```

**Run the full stack locally** (BuildKit required — Docker 23.0+ / Compose v2):
```bash
cp .env.dummy .env   # then fill in real values
docker compose -f docker-compose.yml --profile prod up
```
The `test` profile uses an ephemeral Postgres (`postgres_test_for_django`) with no volume.

**Management commands** (run inside the container or with `poetry run`):
```bash
docker compose exec djangoapp python manage.py init_db --label v1            # seed QuestionSet from ToxTemp_<label>.json
docker compose exec djangoapp python manage.py test_llm_endpoints [--save]   # ping every Azure deployment
docker compose exec djangoapp python manage.py run_evals --experiment X      # evaluation pipeline
python manage.py publish_question_nanopubs --label v1                        # dry run; see "Question identifiers"
```

**Releases**: `python-semantic-release` drives versioning from Conventional Commits on `main`; the version lives in `pyproject.toml:project.version`. Use `feat:`/`fix:`/`docs:` etc. prefixes — commitizen enforces this on `commit-msg`.

## Architecture notes

### LLM resolution chain

`toxtempass.llm.get_llm()` and `resolve_user_llm(user)` resolve which model client to instantiate at request time. The order is:

1. **User preference** — `user.preferences["llm_model"]` (a `"endpoint_index:tag"` string), if still in the admin allowlist and not retired. An empty allowlist means users have no choice and get the default; superusers may pick any model.
2. **Admin default** — `LLMConfig.default_model` (singleton row, pk=1, managed at `/admin/toxtempass/llmconfig/`).
3. **Env-tagged default** — the Azure deployment whose `.env` tag string contains `default:true`.
4. **Legacy fallback** — `OPENAI_API_KEY` env var (`toxtempass/__init__.py` resolves it into `LLM_ENDPOINT` / `LLM_API_KEY` at import time). Deprecated; prefer Azure AI Foundry credentials.

Per-deployment clients are cached with `@lru_cache(maxsize=32)` in `get_llm_for_endpoint()`. The cache key is `(endpoint_index, model_tag, temperature)`. The function dispatches by the deployment's `api:` tag:

| `api:` tag | Class used |
|---|---|
| `openai` | `langchain_openai.ChatOpenAI` (generic OpenAI-compat) |
| `azure-openai` | `langchain_openai.AzureChatOpenAI` (requires `AZURE_E<n>_API_VERSION`) |
| `foundry` | `langchain_azure_ai.chat_models.AzureAIChatCompletionsModel` |
| `anthropic` | `langchain_anthropic.ChatAnthropic` |

Reasoning models (o1/o3/o4/o5/gpt-5*) reject custom temperature; `_is_reasoning_model()` forces temperature=1 for those.

`current_llm_key(user)` snapshots the user's resolved deployment at queue time so a worker uses the same model when the task fires later (regardless of preference changes in between).

### Token budget and the output cap

Two separate limits apply to every drafting call, and they are not
interchangeable.

**Input** is bounded by `max_input_tokens` from the model catalogue
(`toxtempass/model_metadata.py`), which is the API's own input ceiling, not the
advertised context window. `gpt-5.4-mini` advertises 400k and accepts 272k of
input. The document context is truncated to
`max_input_tokens * context_window_estimate_reserve - context_window_headroom_tokens`.
A resolved model with no known ceiling refuses the run rather than guessing —
a guessed ceiling is what once turned an oversized context into 76 empty
answers that reported success.

**Output** is capped at `Config.llm_max_output_tokens` (8,000), passed as
`max_tokens` at every client construction site in `llm.py`; langchain-openai
renames it to `max_completion_tokens` for the models that require it. Sized
against a measured maximum answer of 1,992 tokens (abstentions excluded), so
ordinary drafting never approaches it.

Anything that makes answers longer — tool use, web search, multi-step drafting,
a question set that asks for extended prose — has to be weighed against that
8,000. **On a reasoning model the cap also pays for invisible reasoning
tokens**, so a future model reasoning heavily could exhaust it without writing
anything.

Reaching the cap is detected, not silent: `generate_answer` treats
`finish_reason` of `length` (OpenAI) or `stop_reason` of `max_tokens`
(Anthropic) as a failure and raises `AnswerGenerationError`. The run counts it,
logs the reason internally, and shows the user an alert saying the answer ran
past the length limit. It is never stored as a short answer — a truncated
half-sentence in a regulatory template is worse than an explicit failure.

Raising the cap on Azure frees no input: the input ceiling there is fixed and
does not move with the output request (measured). On Anthropic it does, because
`max_tokens` is validated against the context window together with the input.

### Azure deployment auto-discovery

`toxtempass/azure_registry.py` parses env vars at startup. Convention:

- `AZURE_E<n>_ENDPOINT`, `AZURE_E<n>_KEY`, optionally `AZURE_E<n>_API_VERSION`
- Per-model triple: `AZURE_E<n>_DEPLOY_<TAG>`, `AZURE_E<n>_MODEL_<TAG>`, `AZURE_E<n>_TAGS_<TAG>` (comma-separated `key:value` pairs).

Recognized tag keys include `tier`, `residency`, `provider`, `direct-from-azure`, `version`, `api`, `retirement-date`, `default`. The admin panel surfaces these as privacy badges and retirement countdowns. To retire a model: add `retirement-date:YYYY-MM-DD` to its tag list (soft retire) or delete the three env lines (hard remove).

### Permission model

Object-level permissions go through `django-guardian`. The abstract `AccessibleModel` (in `models.py`) implements recursive `is_accessible_by(user, perm_prefix)` — if the user lacks direct permission, it walks `get_parent()` (Assay → Study → Investigation). `Assay.is_accessible_by` additionally checks `WorkspaceInvestigation` membership: if the parent investigation is shared into a workspace the user belongs to, the assay is accessible — but `delete` is restricted to the assay creator or the investigation owner.

`Person.preferences` is a JSONField holding multiple semantically distinct keys (beta state, tour progress, llm pref, colour mode). All writes must go through `utilities.update_prefs_atomic(user, mutate)`, which serialises with `SELECT FOR UPDATE` — the naive read-modify-write pattern races and clobbers other keys.

### Workspace ownership model

Workspaces are a collaboration mechanism and **do not transfer ownership**. The
ownership chain is always rooted at the `Investigation.owner` field and never
changes when an investigation is shared into a workspace.

Key rules to observe when working in this area:

* **Investigation ownership is permanent.** `Investigation.save()` always grants
  the owner `view_investigation` / `change_investigation` / `delete_investigation`
  guardian permissions. These are *baseline* permissions and must **not** be
  revoked by any workspace lifecycle operation — including workspace deletion,
  investigation removal (`remove_workspace_assay`), and member removal
  (`remove_workspace_member` / `remove_workspace_member_by_email`).

* **The owner check is universal.** Whenever any workspace operation would call
  `remove_perm("view_investigation", user, investigation)`, first check
  `user.id == investigation.owner_id`. If true, skip the revocation — the perm
  is baseline, not workspace-derived, and must be preserved regardless of which
  user's role is being acted upon (including the workspace OWNER themselves).

* **Workspace access is additive.** Adding an investigation to a workspace
  (`add_workspace_assay`) grants `view_investigation` to **all** current
  workspace members, including the workspace owner. Adding a member
  (`add_workspace_member`) grants them `view_investigation` for all
  investigations already shared into the workspace.

* **Removing the sharing link revokes the derived perm** — with two exceptions:
  1. The user is the *owner* of that investigation (baseline perm, never revoke).
  2. The user still has the same investigation shared through a *different*
     workspace they belong to (retained via cross-workspace access).

  This rule applies equally to:
  - `delete_workspace` — all members (including workspace OWNER) may lose perms
  - `remove_workspace_assay` — all members may lose perm for the removed investigation
  - `remove_workspace_member` / `remove_workspace_member_by_email` — the removed
    user may lose perms for all investigations in that workspace

* **Studies and Assays created inside a shared investigation are owned by their
  creator** (`created_by` FK), not by the investigation owner. However, **access
  to those objects is gated entirely by the investigation's sharing status.** If
  a workspace is dissolved and a member no longer has access to the parent
  investigation, they also lose access to every Study/Assay they created inside
  it. This is by design — the investigation is the root that defines the access
  boundary.

* **`delete_workspace` cleanup order (runs inside `transaction.atomic()`):**
  1. Snapshot all `WorkspaceMember` + `WorkspaceInvestigation` rows.
  2. For each member × shared investigation: skip if the member owns
     the investigation *or* still has access via another workspace; otherwise
     revoke `view_investigation`.
  3. Call `workspace.delete()` (CASCADE removes members + investigations rows).

  Note: the workspace OWNER is included in step 2 because they can also hold
  workspace-derived perms (e.g. another member shared their own investigation
  into the workspace). Their baseline perm on *their own* investigations is
  protected by the owner check in step 2.

### Workspace API (external read access)

An external server reads a workspace through `/api/preview/` (`toxtempass/api.py`). The contract is the hand-written `toxtempass/openapi/preview.yaml`, served at `/api/preview/openapi.json` with Swagger UI at `/api/preview/docs/` (CDN, pinned with integrity hashes).

* **A token belongs to a workspace, not a person** (`WorkspaceApiToken`). It reads exactly the investigations shared into that workspace, so it survives its issuer leaving and dies with the workspace. Owners and admins issue and revoke it (cogwheel on the workspace card); only a SHA-256 hash is stored and the secret is shown once. Every member sees the token names as chips in the Members row.
* **One document, many consumers.** `export.generate_json_from_assay` builds the ToxTemp document once; the API detail, the in-app JSON download, the RO-Crate and the Markdown (and so PDF/DOCX/HTML via pandoc) all come from it, so a field added there reaches every format. It is built from an explicit allowlist, never `serialize()` the models: `Assay.processing_log`, `user_alerts` and user ids stay out (server internals and personal data); everything else, including the question set's prompt instructions, is published as is because the project is open science. Change the document and `openapi/preview.yaml` together, and bump `FORMAT_VERSION` when the layout changes. The in-app export differs only in who is named (`credited_ids=None`: everyone, with emails and the owner entry); the RO-Crate download is the exception and names people as the API does (see "RO-Crate export").
* **Names leave the system unless the person opts out, and never an email.** A person is named as an author (name, organization, ORCID iD) if they are *currently* a member of the token's workspace and `Person.credit_by_name` is true; everyone else keeps their place as "Contributor (not named)" so the author count and order stay honest. It is **on by default** (opt-out), one setting for all the person's workspaces, in the Privacy tab (`account.set_credit_by_name`), not on the workspace card. The people it affects are told: the invitation email and page, the email to members when a token is created, and the email to members an admin adds all say it is on and where to switch it off. The same `credited_ids` rule builds the PDF (`export.py`, `credited_ids=None` is the in-app export that names everyone). Free-text answers and file names are the users' own and are returned as written.
* **Joining a workspace is answered by the person.** Adding someone creates a `WorkspaceInvitation`; they get an email explaining ownership, ToxTemps created in other people's investigations, API tokens and the default credit by name, and have no access until they accept (`workspace_perms.accept_invitation`). The invitation email is optional (a switch in the Privacy tab, plus the unsubscribe link) because anyone with a workspace can invite any user; the invitation still waits on the Workspaces tab, where it is answered, and the page there shows the same text. To keep invitations from being used to mail people, `notifications.invitation_limit` caps how many one person sends per day (`Config._workspace_invites_per_user_per_day`) and how often they may invite the same person (`_workspace_invites_per_pair_per_month`), counting declined, withdrawn and unanswered ones but not accepted ones. `WorkspaceMember` therefore still means "accepted member" everywhere. The "added to a workspace" email, sent only for admin adds, is required (staff-only trigger, immediate access). The "token created" email is required too, because members must not be able to miss that an outside server can read the workspace; a workspace may hold only `Config._api_tokens_max_active` active tokens, and a member who objects can leave.
* **PDFs cost a pandoc run, so they are built by the task queue, not in the request.** `POST .../assays/<id>/pdf/` answers `202` with an `ApiPdfJob` (random UUID); the client polls `GET .../pdf-jobs/<id>/` and downloads from `.../file/` once `done`, as often as it likes until it expires (`Config._api_pdf_retention_minutes`, 60). Each token may start one per `Config._api_pdf_cooldown_seconds`, claimed with one atomic `UPDATE` on `last_pdf_at`, and has one unfinished job at a time; `Config._api_pdf_max_active_jobs` caps unfinished jobs across all tokens (503 beyond it). A failed build or a 404 gives the cool-down back. `api.build_pdf_job` never raises (django-q would retry it). The files are disposable: they sit in a temp directory (`Config._api_pdf_dir`), with no volume and no backup, and `api.cleanup_pdf_jobs` (part of `jobs.run_periodic_jobs`, every couple of minutes) deletes expired files, fails jobs that lost their worker, drops records after a day and sweeps strays. The web and queue processes must see the same temp directory; they do while both run in the djangoapp container. The queue has one worker, so a PDF can wait behind a long LLM draft.
* **Versions come from the histories, not from stored snapshots** (`toxtempass/versions.py`). Every saved change to an `Answer`, and every change to an `Assay`'s title, description or questionnaire, is a saved *state*; its id is a UUIDv5 of the history row, so it is stable and needs no storage. One action saves many rows (the answers page saves every answer, and a drafting run saves them as they finish), so the *versions* a person sees (`versions.history`) group them: saves by the same `history_user` (None for the drafting run, which has no request) with at most `Config._version_gap_seconds` between them are one version, represented by its last save. `versions.find` still resolves every individual state, so an id that was listed once keeps working. Grouping happens when the history is read, nothing is stored. `Assay.history` deliberately skips status, logs, flags and saves that change nothing it keeps (`ChangedFieldsHistory`), and goes with the assay when that is deleted; it is also how to find out why a draft was bad (the description goes into the prompt), in the admin's History button. The document (`generate_json_from_assay`) carries `assay.version` and `history`; `GET .../assays/<id>/` is the newest and `.../history/<version uuid>/` an earlier one, rebuilt as of that moment (status and completion time are not recorded; the study, questions and credit setting are read as they are now). **An earlier version shows text that was later changed or removed**, so erasing something for a person means deleting its `Answer.history` / `Assay.history` rows too. A save must go through the model for the history to see it: `queryset.update()` and `bulk_create` leave no row.
* **Versioning is by path.** `preview` promises nothing. A frozen version is `openapi/v<N>.yaml` and may only grow: `.github/workflows/api-contract.yml` runs `oasdiff breaking --fail-on WARN --flatten-allof` against the base branch (a removed field is only a *warning* at the default level), and a frozen file may not be deleted. A breaking change is a new `v<N+1>`, with the old version kept and marked with a `Sunset` header. To freeze: copy `preview.yaml` to `v1.yaml`, route `api/v1/`, and have the views serve that version.
* **The contract tests** (`tests/test_api_contract.py`) check that every route is in the spec and every real response validates against it, status, headers and no undocumented fields included. Change the spec and the code together.

### Async tasks

`django-q2` runs in-process via `manage.py qcluster` (started by `django_startup.sh` unless `TESTING=true`). The cluster uses the Django ORM as its broker (`Q_CLUSTER["orm"] = "default"`). When `DEBUG` or `TESTING` is true, `Q_CLUSTER["sync"] = True` so tasks execute inline. LLM drafting (`process_llm_async`) and ROR lookups run here; emails mostly do not (see below).

### Email notifications

Every email goes through `toxtempass/notifications.py` and starts as an `EmailLog` row, which is both the outbox and the audit trail (visible in the admin).

* **Don't call `send_mail`/`EmailMessage` directly.** Add a kind to `notifications.KINDS`, templates `email/<kind>.txt` and `.html` extending `email/base.*`, and a builder in `_BUILDERS`; then call `notifications.queue_email(kind, user=..., ...)`.
* **Immediate vs delayed.** Without `send_after`, the email is sent in-process right after the transaction commits, because the single qcluster worker can be busy with an LLM draft for a long time. With `send_after`, `run_email_jobs` sends it. That job is part of `jobs.run_periodic_jobs`, which runs every `Config._periodic_jobs_interval_minutes`, scheduled by `manage.py setup_schedules` (called from `django_startup.sh`). In tests, call `notifications.run_email_jobs(now=...)` directly, and wrap immediate emails in `django_capture_on_commit_callbacks(execute=True)`.
* **Spam controls:**
  * `dedup_key` (unique per logical email).
  * Per-user opt-out for kinds marked `optional`. Only emails caused by someone else's action are optional, and they carry a one-click unsubscribe link. Anything a stranger can trigger must be optional; a kind may be required only if just staff or already-accepted members can cause it.
  * A per-recipient daily cap (`Config._email_max_per_recipient_per_day`).
  * A cool-off for workspace emails (`Config._email_cooloff_minutes`): an undone change sends nothing, and several changes are merged into one email.
* **Workspace hooks.** Every path that adds or removes a `WorkspaceMember` (views and admin) must call `notify_member_added` after saving and `notify_access_lost` before deleting. Actions on yourself send nothing.
* **Maintainer emails go to `DJANGO_ADMINS`:**
  * A beta digest daily from `Config._beta_digest_hour` (Europe/Amsterdam), only when confirmed requests are pending.
  * A cost alert when the day's `LLMRun` spend passes `Config._llm_daily_cost_alert_limit` EUR. `AssayCost` is overwritten per run; `LLMRun` is append-only.
  * A failure alert at most hourly, covering failed emails, failed LLM runs and django-q failures.
* **Email confirmation.** `Person.has_confirmed_email` (staff count as confirmed) gates starting LLM drafts, not browsing. New signups are deleted once a link that went out has stayed unused for `Config._unconfirmed_account_delete_days`. A send that fails deletes nobody, but mail the server accepted that never arrived still counts as sent, and accounts no link reached stay until one does. Nobody whose deletion would reach other people (a workspace with other members, an investigation shared into one) is deleted. The resend button says when the link could not be sent; only a sent link counts toward its wait, and a new link replaces any still waiting for a retry. `delete_if_unconfirmed` is off for accounts that predate confirmation; ask those accounts to confirm with `manage.py send_confirmation_requests`.
* **Abuse limits.** Per-IP rate limits (`utilities.is_rate_limited`, `Config._ip_rate_limits`) cover signup, login, password reset and confirmation resends. Signup also has a honeypot field.
* **Development.** With `DEBUG`, emails are printed to the console unless `EMAIL_SEND_IN_DEBUG=true`. Links in emails are built from `SITE_URL`.

### Account and privacy (user menu)

The user menu has four tabs: Workspaces, Settings (appearance, the model choice when there is a real one, staff links), Account and Privacy. Their endpoints live in `toxtempass/account.py`, the rules in `toxtempass/privacy.py`.

* **Email changes** keep the current address until the link sent to `Person.pending_email` is followed; the current address gets a notice.
* **Shared documents.** "Stop sharing" sets `FileAsset.status = withdrawn`. From then on nothing may read the file: every reader of stored files (admin ZIP download, benchmarking, stats) must filter on `status="available"`. After `Config._file_withdrawal_grace_hours` the periodic job deletes it (the `post_delete` signal removes the MinIO object) and writes a `FileWithdrawal` record. Answers are unaffected.
* **Account deletion** is refused while the user owns a workspace with other members (never delete those on their behalf; workspaces nobody else is in go with the account), is a superuser, or created a question set. `privacy.delete_account` removes owned investigations first (`Investigation.owner` is PROTECT); the unconfirmed-signup cleanup uses the same function. Users can download every ToxTemp they can open, except the read-only demo (`privacy.export_toxtemps_zip`, JSON and Markdown), before deleting.

### File storage

All user-uploaded files are stored in **MinIO** (S3-compatible object storage) via `django-storages` with the S3 backend (env: `AWS_S3_ENDPOINT_URL`, `AWS_STORAGE_BUCKET_NAME`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` — required at import time in `settings.py`). There is **no local media folder**; do not use `MEDIA_ROOT`/`MEDIA_URL` or Django's default file upload storage — all uploads must go through the `FileAsset` model and `store_files_to_storage()` in `filehandling.py`. The `FileAsset` model owns the object lifecycle; a `post_delete` signal (`signals.delete_object_from_storage`) removes the underlying object from MinIO when the DB row is deleted. Allowed MIME types and file extensions are gated centrally in `Config.ALLOWED_MIME_TYPES`, `IMAGE_ACCEPT_FILES`, `TEXT_ACCEPT_FILES` (immutable; runtime mutation is blocked).

Export artefacts (PDF, DOCX, etc.) are generated on-the-fly using a `tempfile.TemporaryDirectory` and served directly from memory — they are never written to permanent disk storage. The one exception is the workspace API's PDF, which is built by the task queue and kept for an hour in a temp directory (see "Workspace API").

### Export pipeline

`export.py` uses Pandoc (installed in the djangoapp Dockerfile) for PDF/DOCX/HTML/MD/XML; JSON and the RO-Crate are serialized inline. The trusted Pandoc options live in `Config.EXPORT_MAPPING` (read-only `MappingProxyType`). A type is allowed only with entries in both `EXPORT_MAPPING` and `EXPORT_MIME_SUFFIX`; a new type also needs its branch in `export_assay_to_file` (or a place in `PANDOC_EXPORT_TYPES`) and its menu items in `answer.html` and `tables.py`.

### RO-Crate export

`toxtempass/rocrate.py` turns the export document into an RO-Crate (`ro-crate-metadata.json`, the download `toxtemp_<title>-ro-crate-metadata.json`). Nothing is hand-rolled: the crate is built with the official library, `rocrate` (ro-crate-py), and `tests/test_rocrate.py` checks it with the official validator, `roc-validator` (dev group, `ro-crate-1.3`, REQUIRED). The tests need network: the validator fetches the RO-Crate context (CI starts with an empty cache every run). The validator passes its graph checks when it cannot load a crate, so the tests load it with rdflib first and fail if that fails.

* **Accepted answers only, never drafts.** A question with no accepted answer is left out, and so are documents only drafts were made from.
* **Provenance in PROV-O, generation claimed only where it happened.** Every answer `prov:wasGeneratedBy` `#answer-acceptance` (an `AcceptAction`/`prov:Activity` associated with the authors as a group; who accepted which answer is not exported). An answer a drafting run produced (`llm_abstained` is set only by a run) also `prov:wasDerivedFrom` every document the run had (decided 2026-12-03, rather than parsing its "(Source: …)" notes) and `prov:wasInfluencedBy` `#answer-generation`, which `prov:used` them and `prov:wasAssociatedWith` ToxTempAssistant; the acceptance `prov:wasInformedBy` it. Answers typed by hand are not claimed, and a ToxTemp with none has no generation.
* **Source documents are referenced, never included** (upload consent covers storage with us only, and papers are rarely ours to pass on): by name, plus `sha256`, `contentSize` and `encodingFormat` when the file is stored and still shared (`FileAsset.status="available"`), so any copy can be checked against it. A withdrawn file is not read. DOIs are not captured yet.
* **People as the API names them:** the download uses `credited_ids` of every author, so nobody is named by email and someone without a name stays "Contributor (not named)".
* **Types, chosen from the official profiles:** the test method is a Bioschemas `LabProtocol` (the type the ARC/ISA profiles use for a method's planned instructions; ISA's Assay is measurement data, which a ToxTemp is not), each answered question a schema.org `Question` with its `acceptedAnswer`, and the template article is `isBasedOn` with its CC BY 4.0 licence. No licence is granted for ToxTemp content: the crate says "ALL RIGHTS RESERVED BY THE AUTHORS".
* **Rerun the official check by hand** on a saved crate: put it in an empty folder as `ro-crate-metadata.json` and run `rocrate-validator validate --profile-identifier ro-crate-1.3 --no-auto-profile <folder>`.

### Question identifiers (nanopublications)

Every section and question of a published question set has a persistent IRI: the set's label plus ToxTemp's own number, e.g. `https://w3id.org/toxtempassistant/questions/v1/5.2` (`toxtempass/question_iris.py`). `manage.py publish_question_nanopubs` publishes one nanopublication per term (the set, each section, question and sub-question) that introduces that IRI, then an index, which is the release. Only titles and question text are published. Guidance, seed answers and LLM instructions stay in the app (a test checks this), and answers are never published.

* **ToxTemp stays the authors'.** The set is "ToxTemp question set" (one name for every version; its version, `v1`, is in its IRI and its `owl:versionInfo`); its description says these are the questions ToxTempAssistant uses, and it is a `skos:ConceptScheme` that cites the paper with CiTO (`cito:citesAsSourceDocument` its DOI) and has `dct:conformsTo` the FIP Wizard's ToxTemp record, which is what FAIR Implementation Profiles declare, and OECD Guidance Document 211 (GD211, the guidance on describing non-guideline in vitro test methods that ToxTemp was made to fulfil). Do not make the set a FAIR-enabling resource; that would put a second ToxTemp in the FIP catalogue. Krebs et al. are cited by DOI only: the `reference` string in `ToxTemp_v1.json` gives the pages of Box 1, the questionnaire (685–692), not the article's (682–699). The set's description is published with the first term and frozen, so it says nothing a later term could contradict; whether a question quotes the paper is said by that question's own provenance.
* **Versioning.** The IRI is the question in one version, so an answer always points at the question it answered. The nanopublication is the wording (its hash makes changes visible), the index the release. **A published set is frozen**, like a published paper: changed wording, an added or a removed term belongs in a new set (`ToxTemp_v2.json`, label `v2`, IRIs `…/v2/…`). There, a question that is unchanged should `skos:exactMatch` its v1 IRI (the concept template allows it); build that when the first v2 comes. `publish()` refuses a changed set (`frozen_problems`), and a test fails when `ToxTemp_<label>.json` no longer matches its committed live lookup file. The one exception is published wording that is ours and not a question's (the set's name and description, the sub-questions' labels): `--publish live --supersede` publishes a new version of each changed one and a new release, each superseding the old (same IRIs; a question's text never changes).
* **In the export.** `generate_json_from_assay` gives every section and question an `iri`, and the assay `question_set_iri` and `question_set_release` (the index), read from `question_iris.release(label)`: the committed live lookup file, complete only once the index is in it. A section or question whose wording in the database differs from the published wording gets `null`, never an IRI pointing at different words. Everything is `null` until the set is published.
* **Compare before the first publish.** Publishing freezes the file's wording, so first run `--compare-export <a ToxTemp downloaded as JSON from production>`: it lists every section and question the production database words differently from the file. A new question set is also compared with the paper itself, not with an export of this app: for v1 that comparison (Box 1, 2026-12-19) found that 9.3 had lost three questions and 4.9 a capital letter, restored by migration 0051; `ADAPTED_QUESTIONS` records the rest.
* **A first few questions.** `--only 1.1,5.2` publishes just those questions with their sections and the set (the set carries the link to ToxTemp). The index, the release, waits until every term is published, so a later run without `--only` completes the set; until then the app gives no IRIs, because `question_iris.release` needs the index.
* **Dry run by default.** `--publish test` and `--publish live` sign with the maintainer's own key in `~/.nanopub` (their ORCID iD) and need the optional group (`poetry install --with nanopub`). The maintainer runs these two steps, not Claude. A nanopublication cannot be deleted, and only the key that signed it can retract it; the key is backed up outside the repo.
* **The lookup file is the record.** `myocyte/nanopubs_ToxTemp_<label>.live.json` holds, per number, the IRI, the published label and definition, the nanopublication and the signed TriG that was sent (`trig`). An entry is written, marked `pending`, before it is sent, so a rerun after a failure sends the same signed bytes again and never signs a second one; the mark goes once the registry answers 201. Commit and push it right after every live run: it is the only record of what was published. Never delete it to start over. Before it asks to go ahead, a live run asks the query service what the network already holds of the set (the IRIs introduced, and any release naming the set), counting a retraction or supersession only if the same key signed it. It refuses when the network holds something the file does not record (restore the file from git instead), or a term introduced by more than one nanopublication (retract the extra one with the key that signed it); everything else that can refuse also runs before the prompt. Only one run at a time may use a file (a lock beside it). On live, each nanopublication that got its 201 is then read back from the other registry, the one `https://w3id.org/np/…` resolves through, also when the run stops halfway. If the registry keeps refusing a `pending` entry, check whether its nanopublication resolves (`https://w3id.org/np/RA…`): if it does, remove only its `pending` mark; if not, remove only that entry; never the file. Test and live are separate networks; the test file is gitignored, and one left by an older run may refuse test runs after a change of shape: move it aside to rehearse.
* **Citation.** Krebs et al. 2019 is the source. A question copied word for word is `prov:wasQuotedFrom` its DOI, and claims no provenance template (none describes a quotation). Wording that is ours (the set, the section descriptions, the sub-questions, which split 1.2 into lettered items, and the questions in `ADAPTED_QUESTIONS`) is `prov:wasDerivedFrom` the DOI and `prov:wasAttributedTo` the publisher, which is how CC BY's "indicate if changes were made" is met. The publisher is only `dct:creator` of the nanopublication. Live publishing is refused until the label has an entry in `ADAPTED_QUESTIONS`.
* **Shape.** Questions follow the Nanodash template "Defining a new SKOS concept", which allows only type, prefLabel, definition, broader, related, exactMatch and inScheme. Another predicate breaks the template link. The label is ToxTemp's heading, number included ("5.2 Endpoint(s) of the test method"; a sub-question, which ToxTemp does not title, its number and its question: "1.2a Which toxicological target … is modelled? (8.1)"), the way the FIP questions carry their codes ("FIP Question F1-D"); there is no `skos:notation`. The set's assertion has no template; it lists its sections with `skos:hasTopConcept`, and its provenance and pubinfo claim the same templates as the sections'.
* **Resolving.** The IRIs resolve once `ids/toxtempassistant/.htaccess` is merged into the perma-id/w3id.org repository (not yet, as of 2026-12-03), maintained under the maintainer's GitHub account: `questions/…` answers 303 to `https://nanodash.knowledgepixels.com/term?id=<the IRI>`, the bare namespace 302 to the app. Submit or change it only after the live publish, so the redirect targets exist when it is reviewed.

### User onboarding tour

Selectors and help text for the in-app tour live in `Config.user_onboarding_help`, keyed by URL name (`overview`, `add_new`, `create_assay`, `answer_assay_questions`).

### Error/status surfacing

`Assay.status_context` accumulates user-visible error/info messages; `utilities.add_status_context()` truncates to `Config.status_error_max_len` while preserving the most recent entry. Full tracebacks go to the rotating file handler at `myocyte/logs/django-errors.log` (volume-mounted; survives container rebuilds). Correlation IDs in `status_context` point back to entries in that log.

### Front end (Bootstrap 6)

The UI is Bootstrap 6 (currently `6.0.0-alpha.2`). Class names follow v6: responsive prefixes (`md:d-none`, `lg:col-4`), colours as `fg-*`/`bg-*`, buttons and badges as a variant plus a theme (`btn-solid theme-primary`), `dialog`/`drawer`/`menu` instead of modal/offcanvas/dropdown, native `<dialog>` and `<details>` markup. The spacing scale differs from v5: `-5` is 1rem, `-3` is .5rem.

* **CSS is our own build.** `scss/bootstrap.scss` configures Bootstrap's Sass (`@use ... with`) and adds the "orange" theme colour for the RISK-HUNT3R breakdown; `npm run build:css` (from `myocyte/`) compiles it and runs Bootstrap's PostCSS step that adds the `--bs-` prefix, into the committed `toxtempass/static/toxtempass/bootstrap.min.css`. Customise Bootstrap there, not with CSS on top.
* **JS comes from the CDN** as an ES module, pinned by the import map in `base.html` with its hash; keep its version equal to `package.json`. v6 has no `window.bootstrap`, so a small module in `base.html` sets it for the inline scripts. Modules run after the page is parsed, so inline code may only touch `bootstrap.*` from `DOMContentLoaded` or later.
* **Light and dark mode** follow the OS unless the user picks Light or Dark under Settings → Appearance (`Person.preferences["color_mode"]`, `account.set_color_mode`; "system" is stored as no key). `base.html` renders the choice as `data-color-mode` on `<html>`, and a script at the top of the page turns it, or `prefers-color-scheme` for system, into `data-bs-theme` before the stylesheet loads (some v6 rules, like the `<select>` chevron, only react to the attribute). So never hard-code a colour: use the tokens (`var(--bs-fg-body)`, `--bs-bg-1`, `--bs-border-color`, `--bs-primary-bg`) or `fg-*`/`bg-*` classes, and `color-mix()` for transparency. Artwork made for a light background (the partner logos) sits in a `data-bs-theme="light"` panel.
* **Page CSS goes in `@layer custom { … }`** inside each `<style>` block. Bootstrap 6's styles are in cascade layers and its utilities are not `!important`, so unlayered CSS would beat every utility class.
* **Forms** render through `{% load bs6 %}` (`toxtempass/templatetags/bs6.py`), which stands in for django-bootstrap5 with the same tag names until a django-bootstrap6 exists. It supports only the options the templates use and raises on anything else.

## Environment variables

Required for any run (see `.env.dummy` for the full list): `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `AWS_*` (MinIO), the `SMTP_*` settings used by Django email, `SITE_URL` (absolute links in emails) and `DJANGO_ADMINS` (maintainer emails). `USE_POSTGRES=true` switches from SQLite to Postgres; if `USE_POSTGRES=true` and `TESTING=true`, `POSTGRES_HOST` must equal `postgres_test_for_django` (settings.py raises otherwise). Azure AI Foundry credentials (`AZURE_E<n>_ENDPOINT`, `AZURE_E<n>_KEY`) are required for non-test runs.

## Conventions to honour

- **Conventional Commits** are enforced on `commit-msg` by commitizen — releases depend on this.
- The `.secrets.baseline` is checked by `detect-secrets`; if you add an intentional fixture-like secret, regenerate the baseline rather than disabling the hook.
- Don't run `git add .` blindly — `.env`, `db.sqlite3`, and `backups/` live in the tree and are gitignored, but new untracked artifacts can slip in.
- Workspace cards exist twice: rendered by the server (`workspace_card_*.html`) and built in the browser (`workspace_js.html`, for a workspace just created). Keep their markup in step (column wrapper, owner chip with the key, settings cogwheel), and never put Django tags inside the script's HTML strings: they run once, when the page loads, not when the card is built. `test_workspace_invitations.py` renders the script and checks this.
- the central location for app specific constants are registered in /myocyte/toxtempass/__init__.py Config function.
- Avoid using custom CSS defintions. Use Bootstrap 6 utility classes whenever possible. For example use `fs-xs` to `fs-6xl` instead of changing font-size as CSS. 
