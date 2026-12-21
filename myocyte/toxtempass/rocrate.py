"""One ToxTemp as an RO-Crate, built with the official library (ro-crate-py).

The crate is built from the export document (``export.generate_json_from_assay``),
never from the models, so the allowlist, past versions and naming rules carry over.
Only answers the authors accepted go in; drafts never do.

The ToxTemp's subject is a Bioschemas ``LabProtocol``, the type the ARC and ISA
RO-Crate profiles use for the planned instructions of a method. Each answered
question is a schema.org ``Question`` with its ``acceptedAnswer``. Validity is checked
in the tests with the official validator (rocrate-validator).

Provenance is PROV-O. Every answer ``prov:wasGeneratedBy`` the authors' acceptance
(an activity associated with the authors as a group: the app does not say which
author accepted which answer). An answer a run here drafted also ``prov:wasDerivedFrom``
the documents its run had and ``prov:wasInfluencedBy`` the generation, which
``prov:used`` them; the acceptance ``prov:wasInformedBy`` the generation. The documents
are referenced, never included (consent covers storage with us only): by name, and
by SHA-256, size and media type when the file is stored.
"""

from datetime import datetime

from rocrate.model.contextentity import ContextEntity
from rocrate.model.person import Person
from rocrate.rocrate import ROCrate

from toxtempass import Config

# No licence has been granted for ToxTemp content: the authors keep their rights
# (the ARC profiles' wording). The question text is the template's, CC BY 4.0.
LICENSE = "ALL RIGHTS RESERVED BY THE AUTHORS"
LICENSE_DESCRIPTION = (
    "No licence is granted for this ToxTemp: its authors keep all rights. The "
    "questions are from Krebs et al. (2019), licensed CC BY 4.0."
)
CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"
TEMPLATE_TITLE = (
    "Template for the description of cell-based toxicological test methods to allow "
    "evaluation and regulatory use of the data"
)
KEYWORDS = (
    "ToxTemp, metadata template, cell-based toxicological test methods, "
    "New Approach Methodologies"
)


def _seconds(value: str | None) -> str | None:
    """Return an ISO 8601 timestamp to the second, keeping its UTC offset."""
    if not value:
        return None
    return datetime.fromisoformat(value).replace(microsecond=0).isoformat()


def _accepted(document: dict) -> list[tuple[dict, str]]:
    """Return the questions with an accepted answer and their names, in order.

    A main question is named by its subsection title ("3.2 Overview of …"), a
    sub-question by its number and letter ("1.2a"), in the order they were created.
    """
    named = []
    for section in document["sections"]:
        for subsection in section["subsections"]:
            title = subsection["title"]
            number = title.split(" ", 1)[0] if title[:1].isdigit() else title
            questions = sorted(
                subsection["questions"],
                key=lambda q: (q["parent_question_id"] is not None, q["id"]),
            )
            subs = [q for q in questions if q["parent_question_id"] is not None]
            for question in questions:
                answer = question["answer"]
                if not answer["accepted"] or not (answer["text"] or "").strip():
                    continue
                if question["parent_question_id"] is None:
                    named.append((question, title))
                else:
                    index = subs.index(question)
                    letter = chr(ord("a") + index) if index < 26 else str(index + 1)
                    named.append((question, f"{number}{letter}"))
    return named


def build_crate(
    document: dict, landing_url: str, files: dict[str, dict] | None = None
) -> dict:
    """Return the RO-Crate metadata (``ro-crate-metadata.json``) of one ToxTemp.

    ``document`` is the output of ``generate_json_from_assay``; ``landing_url`` is
    the ToxTemp's page and becomes the crate's identifier. ``files`` maps a source
    document's name to what identifies its stored file (``sha256``, ``contentSize``,
    ``encodingFormat``).
    """
    files = files or {}
    assay = document["assay"]
    metadata = document["metadata"]
    config = metadata["config"]

    crate = ROCrate()
    # The RO-Crate context has no LabProtocol; the ARC crates add the same term.
    crate.metadata.extra_terms["LabProtocol"] = "https://bioschemas.org/LabProtocol"
    crate.name = f"ToxTemp: {assay['title']}"
    crate.description = (
        assay["description"] or f"ToxTemp of the test method {assay['title']}."
    )
    crate.license = crate.add(ContextEntity(
        crate,
        "#license",
        properties={
            "@type": "CreativeWork",
            "name": LICENSE,
            "description": LICENSE_DESCRIPTION,
        },
    ))
    crate.keywords = KEYWORDS
    root = crate.root_dataset
    root["identifier"] = landing_url
    root["url"] = landing_url
    for key, value in (
        ("dateCreated", _seconds(assay["submission_date"])),
        ("dateModified", _seconds(assay["last_modified"])),
    ):
        if value:
            root[key] = value

    # People in author order. The document only carries an email in the in-app
    # export, and it is never copied.
    organizations: dict[str, ContextEntity] = {}
    creators = []
    for index, author in enumerate(metadata["authors"], start=1):
        orcid = (author.get("orcid_id") or "").rsplit("/", 1)[-1]
        person = Person(
            crate,
            f"https://orcid.org/{orcid}" if orcid else f"#person-{index}",
            properties={"name": author["name"]},
        )
        org_name = author.get("organization")
        if org_name:
            if org_name not in organizations:
                organizations[org_name] = crate.add(ContextEntity(
                    crate,
                    f"#organization-{len(organizations) + 1}",
                    properties={"@type": "Organization", "name": org_name},
                ))
            person["affiliation"] = organizations[org_name]
        creators.append(crate.add(person))
    if creators:
        crate.creator = creators

    # The questionnaire: accepted answers only.
    questions = []
    generated = []  # accepted answers a drafting run here wrote first
    sources: dict[str, ContextEntity] = {}
    for question, name in _accepted(document):
        answer = crate.add(ContextEntity(
            crate,
            f"#answer-{question['id']}",
            properties={
                "@type": "Answer",
                "name": f"Answer to {name}",
                "text": question["answer"]["text"],
            },
        ))
        questions.append(crate.add(ContextEntity(
            crate,
            f"#question-{question['id']}",
            properties={
                "@type": "Question",
                "name": name,
                "text": question["question_text"],
                "acceptedAnswer": answer,
            },
        )))
        # A drafting run here stores the documents it had with the answer.
        # llm_abstained alone does not tell: a draft synced through MCP sets it too.
        # ponytail: a run that could read no document stores none and is not claimed;
        # telling it from an MCP draft needs a marker of its own on the answer.
        if (
            question["answer"]["llm_abstained"] is None
            or not question["answer"]["source_documents"]
        ):
            continue
        generated.append(answer)
        used = []
        for source in question["answer"]["source_documents"]:
            if source not in sources:
                sources[source] = crate.add(ContextEntity(
                    crate,
                    f"#source-{len(sources) + 1}",
                    properties={
                        "@type": "DigitalDocument",
                        "name": source,
                        **files.get(source, {}),
                    },
                ))
            used.append(sources[source])
        if used:
            # The documents the run had in hand; the answer text cites the ones
            # it drew on, as "(Source: …)".
            answer["wasDerivedFrom"] = _single(used)
    method = crate.add(ContextEntity(
        crate,
        "#method",
        # CreativeWork too, so readers that only know schema.org still read it.
        properties={"@type": ["CreativeWork", "LabProtocol"], "name": assay["title"]},
    ))
    if questions:
        method["hasPart"] = questions
    method["conformsTo"] = crate.add(ContextEntity(
        crate,
        metadata.get("toxtemp_iri") or Config.toxtemp_iri,
        properties={"@type": "CreativeWork", "name": "ToxTemp"},
    ))
    crate.mainEntity = method

    # The template the questions come from, credited as CC BY 4.0 asks.
    article_id = metadata.get("reference_toxtemp") or Config.reference_toxtemp
    crate.isBasedOn = crate.add(ContextEntity(
        crate,
        article_id,
        properties={
            "@type": "ScholarlyArticle",
            "name": TEMPLATE_TITLE,
            "headline": TEMPLATE_TITLE,
            "creditText": "Krebs et al. (2019), ALTEX 36(4), 682–699",
            "license": crate.add(ContextEntity(
                crate,
                CC_BY_4,
                properties={
                    "@type": "CreativeWork",
                    "name": "CC BY 4.0",
                    "description": "Creative Commons Attribution 4.0 International",
                },
            )),
        },
    ))

    if not questions:
        return crate.metadata.generate()
    # The authors made each answer final, possibly after editing a model's draft.
    acceptance = crate.add(ContextEntity(
        crate,
        "#answer-acceptance",
        properties={
            "@type": ["AcceptAction", "prov:Activity"],
            "name": "Answers accepted by the authors",
            "description": (
                "The authors accepted these answers, possibly after editing them. "
                "Which author accepted which answer is not recorded here."
            ),
        },
    ))
    if creators:
        acceptance["prov:wasAssociatedWith"] = _single(creators)
    for question in questions:
        question["acceptedAnswer"]["prov:wasGeneratedBy"] = acceptance
    activities = [acceptance]
    if generated:
        generation = crate.add(_generation(crate, config, sources))
        acceptance["prov:wasInformedBy"] = generation
        for answer in generated:
            answer["prov:wasInfluencedBy"] = generation
        activities.append(generation)
    root["mentions"] = _single(activities)
    return crate.metadata.generate()


def _single(values: list) -> object:
    """Return one value bare: RO-Crate 1.3 does not write a one-item list."""
    return values[0] if len(values) == 1 else values


def _generation(
    crate: ROCrate, config: dict, sources: dict[str, ContextEntity]
) -> ContextEntity:
    """Return the PROV-O activity that generated answers before they were accepted."""
    model = config.get("model")
    by = f"a large language model ({model})" if model != "Not recorded" else (
        "a large language model"
    )
    software_url = config.get("github_repo_url") or "#toxtempassistant"
    activity = ContextEntity(
        crate,
        "#answer-generation",
        properties={
            "@type": ["CreateAction", "prov:Activity"],
            "name": "Answers generated with ToxTempAssistant",
            "description": (
                f"ToxTempAssistant generated these answers with {by} from the source "
                "documents. The authors accepted them, possibly after editing."
            ),
            "prov:wasAssociatedWith": crate.add(ContextEntity(
                crate,
                software_url,
                properties={
                    "@type": ["SoftwareApplication", "prov:SoftwareAgent"],
                    "name": "ToxTempAssistant",
                    "url": software_url,
                    "version": config.get("version") or "unknown",
                },
            )),
        },
    )
    if sources:
        activity["prov:used"] = _single(list(sources.values()))
    return activity
