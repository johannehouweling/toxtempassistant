# Handoff: security auditing and identity retention after account deletion

**Status: proposed design, not implemented or approved policy.** Start with
authentication, account deletion and workspace permissions. Keep recovery of a
former account's identifier disabled until the institution approves the purpose,
retention period and recovery procedure.

## What an investigator should be able to establish

Record which account performed an action, when, through which interface, on
which resource and with what outcome. An account reference does not prove who
was at the keyboard. Keep security events separate from operational diagnostics
and scientific provenance. Expiring audit events must not erase research records.

Example: after an assay export and subsequent account deletion, an authorized
reviewer can still see that the same former account performed both actions.
Ordinary views say **Deleted user**. Only an approved investigation can recover
the former account's verified identifier, and only while retention is lawful.

## Data model: Django and PostgreSQL

| Model | Contents and lifetime |
| --- | --- |
| `AuditIdentity` | Random UUID, nullable one-to-one user reference (`SET_NULL`), creation and deletion timestamps. Never reuse for a new account. Remove once unlinked and no longer needed by events, holds or a retained identifier. |
| `AuditEvent` | UUID, UTC timestamp, schema version, typed event, actor type, actor and subject audit identities, workspace/resource references, outcome, source, independent request correlation UUID and validated metadata. Append-only for application writers. |
| `RetainedIdentity` | Optional one-to-one audit identity, `encrypted_identifier` (`BinaryField`), non-secret key version, creation and expiry times. No row for active users. Delete the entire row at expiry. |

Use audit UUIDs for **both** actors and affected people, including membership
targets. Do not put raw user IDs in resource fields or metadata. Event references
must survive account and resource deletion without cascading away history.
Reject unknown metadata fields and values. Allow examples such as export format,
role enums and counts. Exclude credentials, session IDs, names, emails, ORCIDs,
raw requests, exception text, filenames, document contents, prompts and answers.
Do not collect IP addresses or user agents by default.

## Account deletion contract

1. Reconcile all deletion paths with [account privacy logic](myocyte/toxtempass/privacy.py),
   [models](myocyte/toxtempass/models.py) and [privacy tests](myocyte/toxtempass/tests/test_account_privacy.py).
   Cover self-service, staff and bulk operations. Preserve existing ownership,
   access revocation and notification requirements.
2. In one database transaction, resolve the audit identity and check the approved
   policy. Only when justified, encrypt **one** verified identifier before deleting
   the user. Prefer verified email; use ORCID instead only if approved. Never
   copy the account, password hash or profile. No verified identifier means no
   retained payload; do not substitute unverified data.
3. Record `account.deleted` with the correct actor and subject, timestamp the
   unlink, clear the live association and delete the actual user/profile rows.
   Do not soft-delete or rewrite earlier events. Coordinate external side effects
   with transaction commit. Retries must not duplicate events or extend expiry.
4. If retention is disabled, skip the encrypted row entirely. If encryption is
   unavailable, never fall back to plaintext. Before rollout, agree how to handle
   failures without silently losing required evidence or blocking lawful erasure
   indefinitely. Test rollback and alerting without logging identity data.
5. At expiry, remove the encrypted mapping. The remaining UUID still links events;
   treat them as potentially personal data, **not anonymous records**.

## Encryption and authorized recovery

`encrypted_identifier` holds ciphertext for a versioned payload such as
`{"version":1,"type":"email","value":"alice@example.org"}`. Use a reviewed
authenticated encryption scheme with asymmetric key separation or a managed
service with equivalent permissions. Bind the payload to the audit UUID and
key version. Do not invent a cryptographic format or reuse Django's `SECRET_KEY`.

- **Application:** deployment-specific public key or encrypt-only service access.
  Protect the integrity of the public key. No private key or decryption endpoint
  in Django, ordinary admin, container images, database backups or CI/CD.
- **Key custodian:** prefer an approved institutional key service (Azure Key
  Vault is optional). Self-hosters need independently controlled private-key
  storage and a tested recovery arrangement. GitHub Actions Secrets is not a
  retrievable key archive. **No new GitHub secret is required.**
- **Investigator:** obtain case-specific approval, verify expiry and scope, then
  use the independent recovery service with the recorded key version. Audit
  requests, denials and disclosures with investigator, subject UUID, time,
  outcome and opaque case reference. Never log or persist recovered plaintext
  in the audit system. No generic admin decrypt button.
- **Rotation:** encrypt new rows with the current version. Maintain authorized
  recovery for older versions only while justified. Test recovery with synthetic
  data before activation and after rotation. A replacement key cannot recover
  old ciphertext if the original private key is lost.

## Proposed retention and operations

These are deployment proposals, **not GDPR deadlines**. The controller, advised
by the DPO, must document necessity, lawful basis, proportionality, earlier erasure
and exceptions. Publish the policy in the privacy notice and deletion dialog.

| Proposed setting | Initial value | Clock starts |
| --- | --- | --- |
| `AUDIT_RETENTION_SHORT_DAYS` | 180 (failed authentication) | Event time |
| `AUDIT_RETENTION_STANDARD_DAYS` | 365 (ordinary events) | Event time |
| `AUDIT_RETENTION_EXTENDED_DAYS` | 730 (administration and AI configuration) | Event time |
| `AUDIT_IDENTITY_RETENTION_ENABLED` | `false` until explicitly approved | Not applicable |
| `AUDIT_DELETED_IDENTITY_RETENTION_DAYS` | Up to 90 when enabled | Account deletion |

Deletion never restarts event clocks. Remove identity data sooner if no longer
needed. Check expiry at disclosure time even if cleanup has not run. Support
scoped, authorized preservation holds with reasons, review dates and release;
never extend unrelated records. Apply overdue deletions on release.

Provide a separately authorized daily `purge_audit_events` management command
with dry run, bounded batches, aggregate counts, failure alerts and an
`audit.retention_applied` summary. Enforce database permissions separately from
read-only admin. Monitor missed runs and failed writes. Confirm actual backup
retention ([README](README.md) documents 14 days by default). Reapply deletions,
expiry and holds before restored data is returned to service; account for copies
in backups and archives in the notice and recovery procedure.

## Delivery checklist

1. **Foundation:** inventory existing hooks and deletion paths. Define event
   schemas, transaction and failure semantics, permissions, migrations, identity
   creation for existing accounts, centralized recorder and read-only admin.
2. **First vertical slice:** authentication outcomes, account lifecycle,
   workspace membership and role changes. Test actor/subject separation,
   metadata rejection, rollback, retries, disabled retention, deletion and
   re-registration. Verify ordinary users cannot change or delete audit rows.
3. **Before enabling identity retention:** implement expiry and holds, test key
   rotation, tampered ciphertext, unauthorized/expired recovery, disclosure
   auditing, backup restoration and early erasure. Assign a key custodian and
   incident approver. Obtain policy sign-off and publish the recovery runbook.
4. **Expand coverage:** administrative actions, research exports, document
   lifecycle, integration grants and revocations, MCP checkout/sync, AI provider
   configuration, backup and recovery. Assign alert owners and review event
   volume, access and retention at least annually.

**First implementation PR:** ship the recorder, read-only review and tested
account lifecycle with retention off. Do not collect recoverable identifiers
merely because a public key is configured.
