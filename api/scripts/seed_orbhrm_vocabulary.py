"""
api/scripts/seed_orbhrm_vocabulary.py
─────────────────────────────────────
ORBHRM accuracy plan, Phases B1 + B2 — seed value grounding for ORBHRM:

  1. Declare PYCODMAS as a code lookup source (B1) so
     POST /api/v1/code-domains/{ds}/index can build the code-value catalog.
  2. Bind the highest-traffic business phrases to exact codes (B2) via
     glossary_terms.resolves_to.

    .venv/Scripts/python.exe scripts/seed_orbhrm_vocabulary.py            # dry run
    .venv/Scripts/python.exe scripts/seed_orbhrm_vocabulary.py --apply    # write

THE CURATION DEPENDENCY CANNOT BE ENGINEERED AROUND
───────────────────────────────────────────────────
Step 2 is ORGANISATIONAL CONVENTION. The code catalog will faithfully show all
sixteen leave codes, and every similarity metric will still prefer the
literally-named "SICK LEAVE WITH HALF PAY" (004) for "sick leave" — only a
person from HR knows the business means MEDICAL LEAVE (003). Every binding
below is therefore marked PENDING HR CONFIRMATION. Do not `--apply` step 2
until someone who owns the HR process has confirmed each mapping; pass
`--sources-only` to apply step 1 alone. A wrong binding is worse than none —
it becomes a hard constraint the critic enforces.

After applying: index code domains (Datasource page -> Code Domains tab, or
POST /api/v1/code-domains/{ds}/index?schema_name=ORBHRM), then open each
glossary term to confirm no "code does not exist" warning appears.
"""

from __future__ import annotations

import asyncio

from _orbhrm_seed_common import assert_datasource, banner, base_parser  # noqa: E402

LOOKUP_SOURCE = {
    "table_name": "PYCODMAS",
    "discriminator_column": "PYHDRCDE",
    "code_column": "PYSOFCDE",
    "label_column": "PYCODDES",
    # PYCODMAS rows use company code '999' (employee tables use '200') — see
    # the company-code trap in the ORBHRM suite's case 2.
    "filter_column": "PYCOMCDE",
    "filter_value": "999",
    # Referencing columns store PYHDRCDE || PYSOFCDE, e.g. PYEMPMAS.PYCATCDE = 'CT002'.
    "reference_format": "concatenated",
}

# (keyword, long_form, category, description, resolves_to) — ALL PENDING HR CONFIRMATION.
BINDINGS = [
    (
        "sick leave", "Medical Leave", "Leave",
        "Organisation convention (PENDING HR CONFIRMATION): 'sick leave' means "
        "Medical Leave, leave type LV/003.",
        {"table": "PYCODMAS", "discriminator": "PYHDRCDE", "discriminator_value": "LV",
         "code_column": "PYSOFCDE", "codes": ["003"],
         "note": "Org convention: 'sick leave' means Medical Leave (003), NOT the literally-named "
                 "SICK LEAVE codes 004/005."},
    ),
    (
        "officer", "Officer category", "Employee category",
        "Employee category Officer (PENDING HR CONFIRMATION): PYEMPMAS.PYCATCDE = 'CT002'.",
        {"table": "PYCODMAS", "discriminator": "PYHDRCDE", "discriminator_value": "CT",
         "code_column": "PYSOFCDE", "codes": ["002"],
         "note": "Employee category Officer is CT/002 (stored on PYEMPMAS.PYCATCDE as 'CT002')."},
    ),
]


async def run(apply: bool, datasource_id: str, tenant: str, schema: str, sources_only: bool) -> None:
    import uuid

    from sqlalchemy import select

    from app.db.models.code_domain import CodeLookupSource
    from app.db.models.glossary import GlossaryTerm
    from app.db.session import AsyncSessionLocal
    from app.modules.glossary.schemas import ResolvesTo

    async with AsyncSessionLocal() as db:
        ds_name = await assert_datasource(db, datasource_id, tenant)
        banner(apply, ds_name, schema)
        ds_uuid = uuid.UUID(datasource_id)

        # ── 1. Lookup source ────────────────────────────────────────────────
        existing = (await db.execute(select(CodeLookupSource).where(
            CodeLookupSource.datasource_id == ds_uuid,
            CodeLookupSource.tenant_id == tenant,
            CodeLookupSource.schema_name == schema,
            CodeLookupSource.table_name == LOOKUP_SOURCE["table_name"],
            CodeLookupSource.discriminator_column == LOOKUP_SOURCE["discriminator_column"],
        ))).scalar_one_or_none()
        if existing:
            print(f"[source] {LOOKUP_SOURCE['table_name']}.{LOOKUP_SOURCE['discriminator_column']} already declared — skipped")
        else:
            print(f"[source] DECLARE {LOOKUP_SOURCE}")
            if apply:
                db.add(CodeLookupSource(datasource_id=ds_uuid, tenant_id=tenant, schema_name=schema,
                                        created_by="seed_orbhrm_vocabulary", **LOOKUP_SOURCE))

        # ── 2. Glossary bindings ────────────────────────────────────────────
        if sources_only:
            print("\n[glossary] skipped (--sources-only)")
        else:
            print("\n[glossary] every binding below is PENDING HR CONFIRMATION")
            for keyword, long_form, category, description, binding in BINDINGS:
                ResolvesTo.model_validate(binding)  # fail loudly on a malformed seed
                term = (await db.execute(select(GlossaryTerm).where(
                    GlossaryTerm.datasource_id == ds_uuid,
                    GlossaryTerm.tenant_id == tenant,
                    GlossaryTerm.keyword == keyword,
                ))).scalar_one_or_none()
                if term is None:
                    print(f"  CREATE  '{keyword}' -> {binding['discriminator_value']} {binding['codes']}")
                    if apply:
                        db.add(GlossaryTerm(tenant_id=tenant, datasource_id=ds_uuid, keyword=keyword,
                                            long_form=long_form, category=category, description=description,
                                            resolves_to=binding, created_by="seed_orbhrm_vocabulary"))
                elif term.resolves_to == binding:
                    print(f"  SAME    '{keyword}' — already bound identically")
                else:
                    print(f"  UPDATE  '{keyword}' binding: {term.resolves_to} -> {binding}")
                    if apply:
                        term.resolves_to = binding

        if apply:
            from app.modules.nl_query.result_cache import bump_context_version
            await bump_context_version(datasource_id, db)
            await db.commit()
            print("\nCommitted. Next: index code domains for this schema.")
        else:
            print("\nDry run complete — nothing written.")


if __name__ == "__main__":
    ap = base_parser("Seed ORBHRM code lookup source + business-term code bindings")
    ap.add_argument("--sources-only", action="store_true",
                    help="Only declare the PYCODMAS lookup source; skip unconfirmed glossary bindings.")
    a = ap.parse_args()
    asyncio.run(run(a.apply, a.datasource_id, a.tenant, a.schema, a.sources_only))
