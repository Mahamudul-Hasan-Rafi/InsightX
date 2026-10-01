"""
app/modules/nl_query/intent/
────────────────────────────
Multi-turn intent classification for the NL-to-SQL chat pipeline.

  contract.py        the structured decision every classifier must produce, its
                     JSON Schema, consistency rules and legacy-label mapping
  history.py         the compact, XML-delimited conversation window the
                     classifier reads (and what it deliberately never reads)
  deterministic.py   high-precision decisions that must not cost an LLM call
  prompts.py         versioned prompts for the lightweight model and verifier
  classifier.py      lightweight model -> validation -> escalation -> verifier
                     -> clarification fallback, plus shadow mode
  context_policy.py  what history downstream SQL generation may see, per
                     conversation relation
  clarification.py   targeted clarification questions

Authorization is never decided here. Every route a classifier can choose is
still subject to table permissions and column governance downstream.
"""
