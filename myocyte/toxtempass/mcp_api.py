"""Personal desktop integration. Never accept workspace tokens or session auth here."""

import json
import math
import secrets
from datetime import timedelta
from functools import wraps
from typing import Literal
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import OuterRef, Q, QuerySet, Subquery
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from guardian.shortcuts import get_objects_for_user
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import config
from .api import hash_token
from .forms import AssayForm, InvestigationForm, StudyForm
from .models import (
    Answer,
    Assay,
    Investigation,
    LLMStatus,
    McpCreationUsage,
    McpSyncBatch,
    Person,
    PersonalMcpGrant,
    Question,
    QuestionSet,
    Study,
)

MCP_API_VERSION = 1


def eligible(user: Person) -> bool:
    """Honor account suspension, email confirmation and the beta wait list."""
    prefs = user.preferences or {}
    return (
        user.is_active
        and user.has_confirmed_email
        and not (prefs.get("beta_signup") and not prefs.get("beta_admitted"))
    )


@never_cache
@login_required(login_url="/login/")
@require_http_methods(["GET", "POST"])
def account(request: HttpRequest) -> HttpResponse:
    """Use the normal browser login and CSRF protection to manage one grant."""
    # An optional desktop hint can narrow the available durations, never extend them.
    storage = request.GET.get("storage")
    if request.method == "GET" and request.headers.get("Accept") != "application/json":
        query = {"mcp": "1"}
        if storage in ("session", "persistent"):
            query["storage"] = storage
        return redirect(reverse("overview", query=query))
    choices = (
        (config._mcp_grant_hours,) if storage == "session" else config._mcp_grant_choices
    )
    current = PersonalMcpGrant.objects.filter(user=request.user)
    grant = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "revoke":
            current.delete()
        elif action == "issue" and eligible(request.user):
            from .authentication import require_recent

            if challenge := require_recent(request):
                return challenge
            duration = request.POST.get("hours", str(config._mcp_grant_hours))
            if duration not in {str(hours) for hours in choices}:
                return JsonResponse({"error": "Invalid grant duration"}, status=400)
            grant = "tta_mcp_" + secrets.token_urlsafe(32)
            PersonalMcpGrant.objects.update_or_create(
                user=request.user,
                defaults={
                    "digest": hash_token(grant),
                    "expires_at": timezone.now() + timedelta(hours=int(duration)),
                    "allow_creation": request.POST.get("create") == "yes",
                    "allow_drafts": request.POST.get("scope") == "draft",
                },
            )
        else:
            return HttpResponse(status=403)
    active = current.filter(expires_at__gt=timezone.now()).first()
    data = {
        "active": active is not None,
        "allow_creation": bool(active and active.allow_creation),
        "allow_drafts": bool(active and active.allow_drafts),
        "expires_at": active.expires_at.isoformat() if active else None,
        "hours": config._mcp_grant_hours,
        "choices": choices,
        "eligible": eligible(request.user),
    }
    if grant:
        data["grant"] = grant
    return JsonResponse(data)


def personal(view):  # noqa: ANN001, ANN201
    """Resolve an active personal grant on every request, ignoring browser cookies."""

    @never_cache
    @wraps(view)
    def wrapped(request: HttpRequest, **kwargs: int) -> JsonResponse:
        header = request.headers.get("Authorization", "")
        grant = None
        if header.startswith("Bearer tta_mcp_"):
            grant = (
                PersonalMcpGrant.objects.select_related("user")
                .filter(
                    digest=hash_token(header[7:]),
                    expires_at__gt=timezone.now(),
                )
                .first()
            )
        if not grant or not eligible(grant.user):
            return JsonResponse(
                {"error": "Personal grant required"},
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if request.headers.get("X-TTA-MCP-Version") != str(MCP_API_VERSION):
            return JsonResponse(
                {"error": "incompatible_api_version", "api_version": MCP_API_VERSION},
                status=412,
            )
        return view(request, grant, **kwargs)

    return wrapped


@require_GET
@personal
def me(request: HttpRequest, grant: PersonalMcpGrant) -> JsonResponse:
    """Include the grant holder's own email only for an online write preview."""
    approval = request.GET.get("approval") == "1" and (
        grant.allow_creation or grant.allow_drafts
    )
    return JsonResponse(
        {
            "id": grant.user_id,
            **({"author_email": grant.user.email} if approval else {}),
            "api_version": MCP_API_VERSION,
            "permissions": {
                "read": True,
                "drafts": grant.allow_drafts,
                "create": grant.allow_creation,
            },
            "expires_at": grant.expires_at.isoformat(),
            "workspaces": [
                {"id": m.workspace_id, "name": m.workspace.name, "role": m.role}
                for m in grant.user.workspace_memberships.select_related("workspace")
            ],
        }
    )


@require_GET
@personal
def assays(request: HttpRequest, grant: PersonalMcpGrant) -> JsonResponse:
    """Include accessible records, not unrelated assays or legacy empty sets."""
    user = grant.user
    records = (
        Assay.objects.filter(question_set__isnull=False)
        .filter(
            Q(
                study__investigation__shared_in_workspaces__workspace__memberships__user=user
            )
            | Q(
                pk__in=get_objects_for_user(
                    user, "toxtempass.view_assay", accept_global_perms=False
                )
            )
            | Q(
                study__in=get_objects_for_user(
                    user, "toxtempass.view_study", accept_global_perms=False
                )
            )
            | Q(
                study__investigation__in=get_objects_for_user(
                    user, "toxtempass.view_investigation", accept_global_perms=False
                )
            )
        )
        .distinct()
        .order_by("pk")
    )
    return JsonResponse({"assays": list(records.values("id", "title"))})


def snapshot(assay: Assay) -> dict:
    """Bind answer IDs and revisions to this deployment and questionnaire."""
    questions = []
    rows = (
        Question.objects.filter(
            subsection__section__question_set_id=assay.question_set_id
        )
        .select_related("subsection__section")
        .prefetch_related("subsections_for_context")
        .order_by("subsection__section_id", "subsection_id", "pk")
    )
    for q in rows:
        questions.append(
            {
                "id": str(q.pk),
                "text": q.question_text,
                "section": str(q.subsection.section_id),
                "heading": q.subsection.section.title,
                "title": q.subsection.title,
                "parent": q.parent_question_id,
                "guidance": q.additional_llm_instruction,
                "round": q.answering_round,
                "context": sorted(s.title for s in q.subsections_for_context.all()),
                "only_context": q.only_subsections_for_context,
                "only_guidance": q.only_additional_llm_instruction,
                "riskhunt3r": q.riskhunt3r_db_label,
            }
        )
    answers = {}
    latest = Answer.history.model.objects.filter(id=OuterRef("pk")).order_by(
        "-history_date", "-history_id"
    )
    for a in (
        assay.answers.filter(question_id__in=rows.values("pk"))
        .annotate(revision=Subquery(latest.values("history_id")[:1]))
        .prefetch_related("files")
    ):
        answers[str(a.question_id)] = {
            "text": a.answer_text,
            "accepted": bool(a.accepted),
            "abstained": bool(a.llm_abstained),
            "revision": a.revision,
            "linked": bool(a.answer_documents or a.files.all()),
        }
    return {
        "id": assay.pk,
        "title": assay.title,
        "questions": questions,
        "answers": answers,
        "review": reverse("answer_assay_questions", args=[assay.pk]),
        "template": hash_token(
            json.dumps([assay.question_set_id, questions], sort_keys=True)
        ),
    }


@require_GET
@personal
def checkout(
    request: HttpRequest, grant: PersonalMcpGrant, assay_id: int
) -> JsonResponse:
    """Read one accessible draft without file content, paths or logs."""
    assay = Assay.objects.filter(pk=assay_id, question_set__isnull=False).first()
    if not assay or not assay.is_accessible_by(grant.user):
        return JsonResponse({"error": "Not found"}, status=404)
    data = snapshot(assay)
    data["can_draft"] = (
        grant.allow_drafts
        and not (
            assay.demo_lock
            or assay.demo_template
            or assay.status in (LLMStatus.BUSY, LLMStatus.SCHEDULED)
        )
        and assay.is_accessible_by(grant.user, "change")
    )
    return JsonResponse(data)


class Proposal(BaseModel):
    """Answer-only allowlist: no files, reviewer decisions or model instructions."""

    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int | None
    text: str = Field(max_length=50000)
    abstained: bool


class Submission(BaseModel):
    """One atomic batch for a fixed questionnaire."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_uuid: UUID | None = None
    sync_uuid: UUID | None = None
    template: str
    changes: dict[str, Proposal] = Field(min_length=1, max_length=200)


@csrf_exempt  # Only the personal Authorization header authenticates this endpoint.
@require_POST
@personal
@transaction.atomic
def sync(request: HttpRequest, grant: PersonalMcpGrant, assay_id: int) -> JsonResponse:
    """Check the entire batch under lock before writing any proposed answers."""
    if not grant.allow_drafts:
        return JsonResponse({"error": "Draft permission required"}, status=403)
    assay = (
        Assay.objects.select_for_update()
        .filter(pk=assay_id, question_set__isnull=False)
        .first()
    )
    if not assay or not assay.is_accessible_by(grant.user):
        return JsonResponse({"error": "Not found"}, status=404)
    if (
        assay.demo_lock
        or assay.demo_template
        or not assay.is_accessible_by(grant.user, "change")
    ):
        return JsonResponse({"error": "Not editable"}, status=403)
    if assay.status in (LLMStatus.BUSY, LLMStatus.SCHEDULED):
        return JsonResponse({"error": "Assay busy"}, status=409)
    try:
        batch = Submission.model_validate_json(request.body)
    except ValidationError:
        return JsonResponse({"error": "Invalid submission"}, status=400)
    if bool(batch.sync_uuid) != bool(batch.session_uuid):
        return JsonResponse({"error": "Supply both identifiers"}, status=400)
    digest = hash_token(json.dumps(batch.model_dump(mode="json"), sort_keys=True))
    if batch.sync_uuid:
        receipt = McpSyncBatch.objects.filter(
            user=grant.user, assay=assay, sync_uuid=batch.sync_uuid
        ).first()
        if receipt:
            if receipt.digest != digest:
                return JsonResponse({"error": "Batch identifier reused"}, status=409)
            return JsonResponse({"revisions": receipt.revisions})
    rows = list(assay.answers.select_for_update())
    current = {str(a.question_id): a for a in rows}
    base = snapshot(assay)
    if base["template"] != batch.template or len(current) != len(rows):
        return JsonResponse({"error": "Questionnaire or answer conflict"}, status=409)
    allowed = {q["id"] for q in base["questions"]}
    updates = []
    revisions = {}
    conflicts = []
    for key, proposal in batch.changes.items():
        if (
            key not in allowed
            or "\x00" in proposal.text
            or (proposal.abstained and proposal.text)
            or (not proposal.abstained and not proposal.text.strip())
        ):
            return JsonResponse({"error": "Invalid question or text"}, status=400)
        old = base["answers"].get(key)
        if old and (old["accepted"] or old["linked"]):
            conflicts.append(key)
        elif old and (old["text"], old["abstained"]) == (
            proposal.text,
            proposal.abstained,
        ):
            revisions[key] = old["revision"]
        elif (old or {}).get("revision") != proposal.revision:
            conflicts.append(key)
        else:
            updates.append((key, proposal))
    if conflicts:
        return JsonResponse(
            {"error": "Protected or changed answers", "questions": conflicts}, status=409
        )
    for key, proposal in updates:
        answer = current.get(key) or Answer(assay=assay, question_id=int(key))
        answer.answer_text = proposal.text
        answer.llm_abstained = proposal.abstained
        answer.accepted = False
        answer._history_user = grant.user
        answer._change_reason = "External AI draft via local MCP"
        answer.save()
        revisions[key] = answer.history.first().history_id
    if batch.sync_uuid:
        McpSyncBatch.objects.create(
            user=grant.user,
            assay=assay,
            session_uuid=batch.session_uuid,
            sync_uuid=batch.sync_uuid,
            digest=digest,
            template=batch.template,
            revisions=revisions,
            previous={key: proposal.revision for key, proposal in updates},
        )
    return JsonResponse({"revisions": revisions})


class Creation(BaseModel):
    """No client-controlled owner, permissions, accepted answers or publication state."""

    model_config = ConfigDict(extra="forbid", strict=True)
    level: Literal["investigation", "study", "assay"]
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=10000)
    new_investigation: str | None = Field(default=None, min_length=1, max_length=255)
    new_study: str | None = Field(default=None, min_length=1, max_length=255)
    parent_id: int | None = Field(default=None, gt=0)
    question_set_id: int | None = Field(default=None, gt=0)


def questionnaires() -> QuerySet[QuestionSet]:
    """Offer only visible questionnaires containing questions."""
    return QuestionSet.objects.filter(
        is_visible=True,
        pk__in=Question.objects.values("subsection__section__question_set_id"),
    ).order_by("-created_at")  # newest first, the one StartingForm preselects


@csrf_exempt
@require_http_methods(["GET", "POST"])
@personal
@transaction.atomic
def isa(request: HttpRequest, grant: PersonalMcpGrant) -> JsonResponse:
    """List eligible parents or create a single ISA path atomically."""
    user = grant.user
    if request.method == "GET":
        investigations = StudyForm(user=user).fields["investigation"].queryset
        studies = AssayForm(user=user).fields["study"].queryset
        return JsonResponse(
            {
                "investigations": [
                    {
                        "id": i.pk,
                        "title": i.title,
                        "can_create": grant.allow_creation
                        and i.is_accessible_by(user, "change"),
                    }
                    for i in investigations
                    if i.is_accessible_by(user)
                ],
                "studies": [
                    {
                        "id": s.pk,
                        "title": s.title,
                        "investigation_id": s.investigation_id,
                        "can_create": grant.allow_creation
                        and s.is_accessible_by(user, "change"),
                    }
                    for s in studies.select_related("investigation")
                    if s.is_accessible_by(user)
                ],
                "assays": [
                    {"id": a.pk, "title": a.title, "study_id": a.study_id}
                    for a in Assay.objects.filter(
                        study__in=studies, question_set__isnull=False
                    ).select_related("study__investigation")
                    if a.is_accessible_by(user)
                ],
                "questionnaires": [
                    {"id": q.pk, "title": q.display()} for q in questionnaires()
                ],
            }
        )
    if not grant.allow_creation:
        return JsonResponse({"error": "Creation grant required"}, status=403)
    try:
        data = Creation.model_validate_json(request.body)
    except ValidationError:
        return JsonResponse({"error": "Invalid creation request"}, status=400)
    plan = []
    if data.new_investigation is not None:
        if (
            data.parent_id is not None
            or data.level == "investigation"
            or (data.level == "assay" and data.new_study is None)
        ):
            return JsonResponse({"error": "Invalid investigation parent"}, status=400)
        plan.append(Creation(level="investigation", title=data.new_investigation))
    if data.new_study is not None:
        if data.level != "assay":
            return JsonResponse({"error": "Invalid study parent"}, status=400)
        plan.append(Creation(level="study", title=data.new_study))
    plan.append(data)
    # Serialize all of this person's MCP writers, even across different parents.
    user = Person.objects.select_for_update().get(pk=user.pk)
    limited = _creation_limit(user, plan)
    if limited is not None:
        return limited
    created: dict[str, int] = {}
    parent_id = data.parent_id
    for record in plan:
        record.parent_id = parent_id
        obj = _create_record(user, record)
        if isinstance(obj, JsonResponse):
            # Returning a 4xx alone does not roll back earlier inserts.
            transaction.set_rollback(True)
            return obj
        parent_id = obj.pk
        created[record.level] = obj.pk
    now = timezone.now()
    McpCreationUsage.objects.bulk_create(
        [McpCreationUsage(user=user, level=level, created_at=now) for level in created]
    )
    return JsonResponse(
        {"level": data.level, "id": obj.pk, "title": obj.title, "created_ids": created},
        status=201,
    )


def _creation_limit(user: Person, plan: list[Creation]) -> JsonResponse | None:
    """Check one slot per new level while holding the user row lock."""
    now = timezone.now()
    window = timedelta(hours=1)
    usage = McpCreationUsage.objects.filter(user=user)
    usage.filter(created_at__lte=now - window).delete()
    blocked = []
    for record in plan:
        level = record.level
        limit = getattr(user, f"mcp_{level}_limit")
        # The Nth newest event must expire, even after an administrator lowers N.
        timestamp = None
        if limit:
            timestamp = (
                usage.filter(level=level)
                .order_by("-created_at")
                .values_list("created_at", flat=True)[limit - 1 : limit]
                .first()
            )
            if timestamp is None:
                continue
        wait = (
            max(1, math.ceil((timestamp + window - now).total_seconds()))
            if timestamp
            else 0
        )
        blocked.append((not limit, wait, level, limit))
    if not blocked:
        return None
    disabled, wait, level, limit = max(blocked)
    message = (
        f"MCP {level} creation is disabled."
        if disabled
        else f"MCP {level} limit reached ({limit} per rolling hour)."
    )
    return JsonResponse(
        {
            "error": message
            + " No records created. Contact the ToxTempAssistant maintainer"
            " if you need a higher limit.",
            "level": level,
            "limit": limit,
        },
        status=429,
        headers={"Retry-After": str(wait)} if wait else {},
    )


def _create_record(
    user: Person, data: Creation
) -> Investigation | Study | Assay | JsonResponse:
    if (data.level == "investigation") != (data.parent_id is None) or (
        data.level == "assay"
    ) != (data.question_set_id is not None):
        return JsonResponse({"error": "Invalid ISA fields"}, status=400)
    fields = {"title": data.title, "description": data.description}
    if data.level == "investigation":
        form = InvestigationForm(fields, user=user)
        form.instance.owner = user
        siblings = Investigation.objects.filter(owner=user)
    else:
        assay = data.level == "assay"
        # Rebuild choices after each insert so newly created parents are eligible.
        allowed = (
            AssayForm(user=user).fields["study"].queryset
            if assay
            else StudyForm(user=user).fields["investigation"].queryset
        )
        model = Study if assay else Investigation
        parent = (
            model.objects.select_for_update()
            .filter(pk=data.parent_id, pk__in=allowed.values("pk"))
            .first()
        )
        if (
            not parent
            or not parent.is_accessible_by(user)
            or not parent.is_accessible_by(user, "change")
        ):
            return JsonResponse({"error": "Cannot create under this parent"}, status=403)
        if assay:
            questionnaire = questionnaires().filter(pk=data.question_set_id).first()
            if not questionnaire:
                return JsonResponse({"error": "Unavailable questionnaire"}, status=400)
            form = AssayForm({**fields, "study": parent.pk}, user=user)
            form.instance.question_set = questionnaire
            siblings = Assay.objects.filter(study=parent)
        else:
            form = StudyForm({**fields, "investigation": parent.pk}, user=user)
            siblings = Study.objects.filter(investigation=parent)
        form.instance.created_by = user
    if not form.is_valid():
        return JsonResponse({"error": "Check title, parent and description"}, status=400)
    if siblings.filter(title__iexact=form.cleaned_data["title"]).exists():
        return JsonResponse({"error": "Title already used under this parent"}, status=409)
    return form.save()


@never_cache
@login_required(login_url="/login/")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def history(request: HttpRequest) -> HttpResponse:
    """Website-only restoration. Never overwrite a subsequent edit or delete history."""
    from django.shortcuts import render

    user = request.user
    if not eligible(user):
        return HttpResponse(status=403)
    batches = McpSyncBatch.objects.filter(user=user).select_related("assay")
    if request.method == "GET":
        groups = {}
        for batch in batches.order_by("-created_at"):
            if not batch.previous or not batch.assay.is_accessible_by(user):
                continue
            group = groups.setdefault((batch.assay_id, batch.session_uuid), [])
            for key, previous in batch.previous.items():
                revisions = Answer.history.filter(
                    assay_id=batch.assay_id, question_id=int(key)
                ).in_bulk([v for v in (previous, batch.revisions[key]) if v])
                current = revisions.get(batch.revisions[key])
                if current and (not previous or previous in revisions):
                    group.append((batch, key, current, revisions.get(previous)))
        return render(request, "mcp_history.html", {"groups": groups.values()})
    try:
        batch = batches.get(
            assay_id=int(request.POST["assay"]), sync_uuid=UUID(request.POST["batch"])
        )
        key = request.POST["question"]
        previous = batch.previous[key]
    except (ValueError, KeyError, McpSyncBatch.DoesNotExist):
        return HttpResponse(status=404)
    assay = Assay.objects.select_for_update().get(pk=batch.assay_id)
    if (
        assay.demo_lock
        or assay.demo_template
        or not assay.is_accessible_by(user)
        or not assay.is_accessible_by(user, "change")
    ):
        return HttpResponse(status=403)
    rows = list(assay.answers.select_for_update().filter(question_id=int(key)))
    base = snapshot(assay)
    item = base["answers"].get(key)
    if (
        len(rows) != 1
        or not item
        or item["linked"]
        or item["accepted"]
        or item["revision"] != batch.revisions[key]
        or base["template"] != batch.template
        or assay.status in (LLMStatus.BUSY, LLMStatus.SCHEDULED)
    ):
        return HttpResponse(
            "Answer changed, protected or busy. Nothing restored.", status=409
        )
    answer = rows[0]
    old = answer.history.filter(
        history_id=previous, assay_id=assay.pk, question_id=int(key)
    ).first()
    if previous and not old:
        return HttpResponse(status=409)
    answer.answer_text = old.answer_text if old else ""
    answer.llm_abstained = old.llm_abstained if old else None
    answer.accepted = False
    answer._history_user = user
    answer._change_reason = "Restored pre-MCP draft"
    answer.save()
    return redirect("mcp_history")
