"""
app/modules/code_domains
────────────────────────
NL-to-SQL VALUE GROUNDING — Phase B1 of the ORBHRM accuracy plan.

Retrieval (tables) and annotations (columns) ground a question to STRUCTURE.
Legacy schemas also need grounding to VALUES: ORBHRM's `PYCODMAS` holds 76
code domains discriminated by `PYHDRCDE`, and before this module nothing in
the pipeline ever read those rows. A question naming a leave type, employee
category or designation therefore had no route to the right code at all.

Layout:
  rendering.py  pure functions — documents, the size rule, prompt blocks
  indexer.py    reads declared lookup tables from the TARGET database and
                upserts one embedded m3_code_domains row per domain
  retrieval.py  question-time: cosine search + glossary code bindings ->
                prompt blocks and the lookup tables to append
  service.py    source CRUD, domain listing, label propose/approve/reject
  router.py     /api/v1/code-domains/{datasource_id}/...

Everything is a no-op for a datasource that declares no lookup source.
"""
