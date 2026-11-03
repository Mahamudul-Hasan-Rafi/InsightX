"""
app/core/llm_stages.py
──────────────────────
The pipeline stages whose model an admin can choose in the Settings modal
(2026-11-01), and how each one resolves its model when nobody has chosen.

WHY THIS EXISTS
───────────────
The Settings modal offered four slots (SQL generation, Narrative writing,
Column annotation, Embeddings). Stages added since then each borrowed one of
those slots or read a model name from `.env` (INTENT_MODEL,
CONVERSATIONAL_GATE_MODEL, SEMANTIC_CRITIC_MODEL_OVERRIDE ...), so an admin
could neither see nor change what they used without editing the server's
environment and restarting it.

PRECEDENCE, per stage (llm_factory.get_chat(model_stage=...) applies it):
  1. the admin's choice for that stage, stored in
     tenant_model_config.stage_models (migration 0032);
  2. otherwise exactly what the stage did before this existed: its `.env`
     override, served through the borrowed slot's provider, else the
     borrowed slot itself. `default_for()` describes that, so the modal can
     preselect the model each stage really uses.

With no choice stored, every call resolves exactly as it did before — that
is the "no accuracy change until someone picks a model" guarantee.

Only stages whose call sites pass `model_stage=` belong here. The narrative
family (result analyzer, chat replies, chart picker, report, export) keeps
following "Narrative writing", and the annotation family keeps following
"Column annotation".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from app.core.config import settings

# The four slots a stage can borrow, with the labels the Settings modal uses.
SLOT_LABELS = {"sql": "SQL generation", "narrative": "Narrative writing",
               "annotation": "Column annotation"}


@dataclass(frozen=True)
class Stage:
    id: str
    label: str
    description: str
    # Each is read at call time (settings can be patched by tests/benchmarks).
    purpose: Callable[[], str]                 # the slot it borrows
    override: Callable[[], Optional[str]]      # its .env model, if any
    prefer_local: Callable[[], bool]           # .env "always Ollama" switch


def _blank(value: Optional[str]) -> Optional[str]:
    return (value or "").strip() or None


STAGES: tuple[Stage, ...] = (
    Stage("intent_classifier", "Intent classifier",
          "Decides what each message asks for (data, chart, export, chat).",
          lambda: "narrative", lambda: _blank(settings.intent_model),
          lambda: bool(settings.intent_prefer_local)),
    Stage("intent_verifier", "Intent verifier",
          "Re-checks the intent decision when the classifier is unsure.",
          lambda: "narrative", lambda: None, lambda: False),
    Stage("conversational_gate", "Conversational & domain gate",
          "Spots small talk, value requests and out-of-domain questions before any SQL is written.",
          lambda: "narrative", lambda: _blank(settings.conversational_gate_model),
          lambda: bool(settings.conversational_gate_prefer_local)),
    Stage("question_resolver", "Question resolver",
          "Rewrites a follow-up into one standalone question using the conversation.",
          lambda: settings.question_resolver_purpose, lambda: _blank(settings.question_resolver_model),
          # The resolver only honours the gate's local switch together with
          # its own override (agent/nodes/question_resolver.py).
          lambda: bool(settings.conversational_gate_prefer_local) and bool(_blank(settings.question_resolver_model))),
    Stage("table_reranker", "Table reranker",
          "Picks the tables a question needs from the search results.",
          lambda: "sql", lambda: None, lambda: False),
    Stage("query_planner", "Query requirements planner",
          "Plans the schema search and what the answer must contain.",
          lambda: "sql", lambda: None, lambda: False),
    Stage("semantic_critic", "Semantic critic",
          "Reviews the generated SQL against the question before it runs.",
          lambda: settings.semantic_critic_llm_purpose,
          lambda: _blank(settings.semantic_critic_model_override), lambda: False),
)

STAGE_IDS = frozenset(s.id for s in STAGES)
_BY_ID = {s.id: s for s in STAGES}


def get_stage(stage_id: str) -> Stage:
    return _BY_ID[stage_id]


def default_for(stage: Stage, cfg: Any) -> dict[str, Any]:
    """
    What `stage` uses when no choice is stored, computed with the same rule
    llm_factory.get_chat applies: the borrowed slot's provider (cloud only
    when cloud is on and the stage is not pinned local), and the stage's own
    `.env` model when it has one, else the slot's model.
    """
    purpose = stage.purpose()
    override = stage.override()
    provider = getattr(cfg, f"provider_{purpose}", "ollama")
    cloud = provider == "openrouter" and bool(cfg.use_cloud) and not stage.prefer_local()
    model = override or getattr(cfg, f"{'openrouter' if cloud else 'ollama'}_{purpose}_model", None) or ""
    return {
        "provider": "openrouter" if cloud else "ollama",
        "model": model,
        "follows": purpose,
        "follows_label": SLOT_LABELS.get(purpose, purpose),
        # "server_setting": an .env model name decides; "slot": the borrowed
        # Settings slot decides (and changes with it).
        "source": "server_setting" if override else "slot",
    }
