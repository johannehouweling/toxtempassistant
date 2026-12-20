# ToxTempAssistant MCP preview

This is the implementation contract for the connected extension to the standalone
proposal. The first deployment is **local stdio MCP + authenticated Django API**.
The assistant supplies inference. No MCP request starts a server model job.

* One local folder per assay. Local mode needs no account and does not contact
  Django. Choose a local model and a host without cloud forwarding for privacy.
* Online creation and answer submission require researcher confirmation in the
  desktop browser or the terminal. Inspect the outgoing answer text: even without
  quotations or files it may disclose confidential information. No automatic sync.
* Normally the researcher reviews their own work. A collaborator with appropriate
  rights may review a shared assay. Review locally or in the web app. The preview
  keeps local decisions local; only the authenticated web review can mark an
  answer accepted on the server. Never infer human acceptance from uploaded JSON.
* Personal access is separate from a read-only WorkspaceApiToken. Keep workspace
  tokens for institutional reporting or scheduled exports limited to a workspace,
  not a person's private records or attributed changes. ORCID can sign a researcher
  into Django, but its grant is not an API grant to a desktop client.
* Iterate under `/api/preview/mcp/` before freezing `/api/v1/mcp/`. The preview
  uses short-lived personal grants. Plan delegated OAuth authorization code + PKCE
  before general distribution. A later **remote MCP** will expose a restricted
  subset over HTTPS with MCP authorization discovery and reuse Django services.
  It cannot read local paths. Do not expose the local stdio process over HTTP.

## Desktop installation and development

The [standalone MCP repository](https://github.com/johannehouweling/toxtempassistant-mcp)
owns the CLI, offline template, MCP tools, packages and desktop tests. No desktop
checkout or MCP SDK is needed to build or test this Django service.

Apply migration `0053_personal_mcp_grant` before using the preview. Sign in with
ORCID or password, confirm your email and open Account → Local MCP access
(`/account/mcp/`). The default grant is read-only. Each new one replaces the
previous grant and expires after 12 hours by default (up to 31 days, not renewed
by use). **Revoke MCP access on all devices** invalidates that grant for the next
API request, without removing downloaded copies. A desktop link with
`?storage=session` limits issuance in that dialog to 12 hours. `persistent` and
direct visits retain the full selector. These are UI hints, never proof of
device capability or authorization. Only enter
the grant in the local connection tab or terminal, never in chat or config.

## Server contract

The [OpenAPI document](myocyte/toxtempass/openapi/preview.yaml) describes the
personal routes under `/api/preview/mcp/`. `me/` and `assays/` list the current
account's memberships and assays. `assays/{assay_id}/` returns a questionnaire
snapshot and answer revisions without sources. `assays/{assay_id}/sync/` requires
draft permission and accepts only proposed text, abstentions and revision and
template identifiers. Accepted or document-linked answers and conflicts block
the entire batch. Web review remains authoritative for server acceptance.

Run the Django preview and API contract tests with the normal web test settings.
The desktop project tests the same boundary through a mock HTTP transport.

## Desktop authoring

Apply `0054_mcp_creation` before updating the API. Existing grants do not gain creation. All personal requests require `X-TTA-MCP-Version: 1`. `me/` returns `api_version: 1` and `permissions` (read, create, drafts). A mismatch returns HTTP 412 before any operation. Update the older component; do not fall back to browsing. `GET isa/` lists eligible parents and visible questionnaires. `POST isa/` requires explicit creation access, the website form and view/change access on the selected parent. Use the returned numeric IDs, including the questionnaire ID for assays. For one atomic ISA path, supply `new_study` with an assay and either an existing investigation `parent_id` or `new_investigation`. A study may also include `new_investigation`. All records are validated in order and rolled back together on failure. Duplicate sibling titles return 409. Checkout `can_draft` is advisory; `sync/` rechecks every submission. The desktop can create records directly on request. Staged plans and answer submissions use a browser preview. Keep grants private: the API enforces grant and object permissions, not a browser click.

## MCP creation limits

Apply migration `0055_mcp_creation_limits`. In Django admin → Users → select the researcher → MCP creation limits, set the number of new investigations, studies and assays allowed per rolling 60 minutes. Each defaults to 2; 0 disables that type. Limits are per account across grants, devices and workspaces. Only successful MCP creations count. The server locks the user for the atomic request; a blocked level returns HTTP 429 for the entire path. Retry-After is in seconds when time alone can resolve the limit. Do not automatically retry. Contact the ToxTempAssistant maintainer for increased limits. Reads, draft sync and website forms are unaffected.

### Reviewed sync receipts (migration 0056)

Managed online checkouts send paired session_uuid and sync_uuid on sync. These
optional fields leave the standalone CLI request unchanged (contract 1). The
same user, assay and batch ID replay the original receipt, not a new write;
changed payloads conflict. Always reconcile an uncertain result against a fresh
checkout. The account MCP history page groups the signed-in author's batches
and offers per-question restoration only while the submitted revision is current
and editable. A new answer is cleared, not deleted. Restore creates history.
