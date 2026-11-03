"""
eval/resolver_runner.py
───────────────────────
Resolver-only benchmark: does the question resolver turn a follow-up into the
right standalone question — and does a five-turn resolver window help?

WHY THIS EXISTS (2026-10-29)
────────────────────────────
eval/leak_runner.py scores the SQL of a live two-turn conversation. That makes
every trial pay for the whole pipeline (retrieval, SQL generation, critic,
execution, narrative) and can never put a restriction more than one turn back,
so it can neither measure the resolver cheaply nor test its window. This
harness isolates the two stages that decide how a follow-up is understood:

  1. the REAL graph front half (deterministic gate, export detector, intent
     classifier) runs once per case and repeat, exactly as chat runs it — with
     the three-turn `messages` window chat/service.py loads;
  2. the captured state is then handed to the question resolver once per ARM,
     so every arm resolves the SAME classifier decision and only the resolver
     differs.

Everything after the resolver (context loading, retrieval, SQL, execution,
chat replies) is replaced by no-op stubs in a PRIVATE graph build, so a trial
costs one classifier call (plus its occasional verifier) and one or two
resolver calls. Nothing touches the target database or writes metadata rows.

HISTORY IS A FIXED TRANSCRIPT. Each case lists earlier turns with their
narrative and SQL, rehydrated the way chat/service.py:_load_recent_history
does (narrative as content; sql / route / relation / has_result in
additional_kwargs). Earlier turns are never re-run, so every arm and repeat
sees byte-identical history.

ARMS
────
  old   the resolver as committed at HEAD (loaded from git), with its own model
        settings — narrative purpose, the conversational-gate model, low
        reasoning, 30 s / 650 tokens — and chat's three-turn window. No
        refinement review: HEAD has none.
  new   the working-tree resolver with the current settings (sql purpose,
        medium reasoning, five-turn resolver window, refinement review).
  new3  the working-tree resolver limited to a three-turn window. Run only on
        cases whose history is longer than three turns, where it can differ.

SCORING the resolved (effective) question, case-insensitive substring match:
  must      list of alternative groups; each group needs one hit -> else LOST
  must_not  any hit -> LEAK
A clarification, a reuse of the previous result, or a turn that never reached
the resolver is reported as its own outcome, never silently as a pass.

USAGE
─────
  .venv/Scripts/python.exe -m eval.resolver_runner --datasource "ERA HR DB" --repeat 2 --label window-v1
  .venv/Scripts/python.exe -m eval.resolver_runner --case K1 --arms new -v
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import time
import types
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover - not a reconfigurable stream
    pass

logging.basicConfig(level=logging.WARNING, format="  | %(name)s: %(message)s")

DATASET = Path(__file__).resolve().parent / "datasets" / "orbhrm_resolver_window.jsonl"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
TENANT = "InsightX"
CHAT_WINDOW_TURNS = 3          # chat/service.py _MAX_HISTORY_TURNS
ALL_ARMS = ("old", "new", "new3")


# ── Pure scoring (unit-testable) ─────────────────────────────────────────────

def score_question(case: dict[str, Any], *, route: str, question: str) -> dict[str, Any]:
    """outcome: pass | lost | leak | leak+lost | clarify | reuse | no_sql"""
    if route == "clarification_required":
        return {"outcome": "clarify", "lost": [], "leaked": []}
    if route == "previous_result_action":
        return {"outcome": "reuse", "lost": [], "leaked": []}
    if route != "sql_query" or not question:
        return {"outcome": "no_sql", "lost": [], "leaked": []}
    text = question.casefold()
    lost = ["|".join(group) for group in case.get("must", [])
            if not any(alt.casefold() in text for alt in group)]
    leaked = [v for v in case.get("must_not", []) if v.casefold() in text]
    outcome = ("leak+lost" if leaked and lost else "leak" if leaked
               else "lost" if lost else "pass")
    return {"outcome": outcome, "lost": lost, "leaked": leaked}


def history_messages(case: dict[str, Any]) -> list:
    """The case's transcript as chat/service.py:_load_recent_history rebuilds it."""
    from langchain_core.messages import AIMessage, HumanMessage
    out: list = []
    for turn in case["history"]:
        kwargs: dict[str, Any] = {"route": turn["route"], "failed": False}
        if turn.get("relation"):
            kwargs["relation"] = turn["relation"]
        if turn.get("sql"):
            kwargs["sql"] = turn["sql"]
        kwargs["has_result"] = turn["route"] in ("sql_query", "previous_result_action")
        out += [HumanMessage(content=turn["q"]), AIMessage(content=turn["a"], additional_kwargs=kwargs)]
    return out


def last_turns(messages: list, turns: int) -> list:
    return messages[-2 * turns:]


# ── Private graph: real front half, stubbed back half ───────────────────────

_CAPTURED: dict[str, dict[str, Any]] = {}


def _build_front_graph():
    """
    Compile a PRIVATE copy of the graph whose nodes after the classifier are
    stubs. The module-level names are patched before _build_graph() reads
    them; the cached production graph (get_graph) is never built or touched.
    """
    from app.modules.nl_query.agent import graph

    async def capture(state, config):              # replaces question_resolver
        _CAPTURED[state.get("conversation_id") or ""] = dict(state)
        return {}

    async def stop(state, config):                 # context_loader / table_selector
        return {"selected_tables": []}

    async def noop(state, config):                 # chat / previous_result / export
        return {}

    graph.question_resolver_node = capture
    graph.context_loader_node = stop
    graph.table_selector_node = stop
    graph.chat_node = noop
    graph.previous_result_node = noop
    graph.export_tool_node = noop
    return graph._build_graph()


def _install_prior_results(cases: list[dict[str, Any]]) -> dict[str, str]:
    """
    Serve each case's last SQL result from memory (leak_runner's store), so the
    classifier is told a previous result exists, as it would be in chat.
    """
    from eval import leak_runner
    leak_runner._install_prior_result_store()
    conv_ids: dict[str, str] = {}
    for case in cases:
        conv = str(uuid.uuid4())
        conv_ids[case["id"]] = conv
        sql_turns = [t for t in case["history"] if t.get("sql")]
        if sql_turns:
            t = sql_turns[-1]
            leak_runner._PRIOR[conv] = {
                "question": t["q"], "narrative": t["a"], "columns": list(t["columns"]),
                # Placeholder rows: only the count and columns reach the classifier.
                "rows": [["…"] * len(t["columns"])] * max(1, min(int(t["row_count"]), 3)),
                "row_count": int(t["row_count"]), "visualization": None, "sql": t["sql"],
            }
    return conv_ids


# ── Arms ─────────────────────────────────────────────────────────────────────

def _load_head_resolver():
    """The resolver module exactly as committed at HEAD, under a private name."""
    source = subprocess.run(
        ["git", "show", "HEAD:api/app/modules/nl_query/agent/nodes/question_resolver.py"],
        cwd=_API_DIR, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    module = types.ModuleType("eval_head_question_resolver")
    module.__file__ = "<HEAD>/question_resolver.py"
    # Registered BEFORE exec: the file uses `from __future__ import annotations`,
    # and pydantic resolves its models' string annotations through
    # sys.modules[cls.__module__]. Unregistered, the first validation raised
    # "ResolvedQuestion is not fully defined" and the arm never called a model.
    sys.modules[module.__name__] = module
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


# Settings each arm runs with. HEAD's model call hard-codes purpose="narrative",
# the conversational-gate model and reasoning "low"; its budget settings were
# 30 s / 650 tokens before this branch raised them.
_ARM_SETTINGS = {
    "old":  {"question_rewrite_timeout_seconds": 30.0, "question_rewrite_max_tokens": 650},
    "new":  {},
    "new3": {"question_resolver_history_turns": 3},
}


class _Settings:
    """Temporarily override settings attributes for one arm."""

    def __init__(self, overrides: dict[str, Any]):
        from app.core.config import settings
        self.settings, self.overrides, self.saved = settings, overrides, {}

    def __enter__(self):
        for key, value in self.overrides.items():
            self.saved[key] = getattr(self.settings, key)
            object.__setattr__(self.settings, key, value)

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            object.__setattr__(self.settings, key, value)


async def _run_arm(arm: str, node, captured: dict[str, Any], full_history: list) -> dict[str, Any]:
    from app.db.session import AsyncSessionLocal

    state = dict(captured)
    if arm == "new":
        state["resolver_messages"] = full_history
    elif arm == "new3":
        state["resolver_messages"] = last_turns(full_history, CHAT_WINDOW_TURNS)
    else:
        state.pop("resolver_messages", None)     # HEAD reads `messages` only
    t0 = time.perf_counter()
    with _Settings(_ARM_SETTINGS[arm]):
        async with AsyncSessionLocal() as db:
            try:
                out = await node(state, {"configurable": {"db": db}})
            except Exception as exc:
                await db.rollback()
                out = {"error": f"{type(exc).__name__}: {exc}"}
    merged = {**state, **out}
    route = merged.get("route") or ""
    question = merged.get("effective_question") or ""
    return {"route": route, "effective_question": question,
            "followup_resolved": bool(merged.get("followup_resolved")),
            "relation": merged.get("relation"),
            "notes": [n for n in (merged.get("intent_notes") or []) if str(n).startswith("rewrite:")],
            "clarification": merged.get("clarification_question") or "",
            "error": out.get("error", ""), "seconds": round(time.perf_counter() - t0, 1)}


async def run_case(case, *, front, conv: str, ds_id: str, schema: str, arms, nodes, verbose: bool):
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.service import _initial_state

    full = history_messages(case)
    state = _initial_state(ds_id, schema, case["current"], TENANT, "eval-resolver",
                           history=last_turns(full, CHAT_WINDOW_TURNS), allowed_tables=None,
                           conversation_id=conv)
    state["resolver_messages"] = full
    _CAPTURED.pop(conv, None)
    t0 = time.perf_counter()
    async with AsyncSessionLocal() as db:
        try:
            front_out = await front.ainvoke(state, config={"configurable": {"db": db}})
        except Exception as exc:
            await db.rollback()
            front_out = {"error_message": f"{type(exc).__name__}: {exc}"}
    captured = _CAPTURED.pop(conv, None)
    rec: dict[str, Any] = {
        "id": case["id"], "group": case["group"], "turns_back": len(case["history"]),
        "classifier": {"route": front_out.get("route"), "relation": front_out.get("relation"),
                       "source": front_out.get("intent_source"),
                       "notes": front_out.get("intent_notes") or [],
                       "error": front_out.get("error_message") or "",
                       "seconds": round(time.perf_counter() - t0, 1)},
        "arms": {},
    }
    for arm in arms:
        if arm == "new3" and len(case["history"]) <= CHAT_WINDOW_TURNS:
            continue                                     # identical input to `new`
        if captured is None:
            # The turn never reached the resolver (reuse, chat, clarification):
            # every arm shares that outcome, and no resolver call is spent.
            result = {"route": front_out.get("route") or "", "effective_question": "",
                      "followup_resolved": False, "relation": front_out.get("relation"),
                      "notes": [], "clarification": front_out.get("clarification_question") or "",
                      "error": front_out.get("error_message") or "", "seconds": 0.0,
                      "reached_resolver": False}
        else:
            result = await _run_arm(arm, nodes[arm], captured, full)
            result["reached_resolver"] = True
        result.update(score_question(case, route=result["route"], question=result["effective_question"]))
        rec["arms"][arm] = result
    if verbose:
        print(json.dumps(rec, indent=2, default=str))
    return rec


# ── Report ───────────────────────────────────────────────────────────────────

def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for arm in ALL_ARMS:
        rows = [r for r in records if arm in r["arms"]]
        if not rows:
            continue
        by_group: dict[str, Counter] = defaultdict(Counter)
        for r in rows:
            by_group[r["group"]][r["arms"][arm]["outcome"]] += 1
        out[arm] = {"trials": len(rows),
                    "outcomes": dict(Counter(r["arms"][arm]["outcome"] for r in rows)),
                    "by_group": {g: dict(c) for g, c in by_group.items()},
                    "mean_seconds": round(sum(r["arms"][arm]["seconds"] for r in rows) / len(rows), 1)}
    return out


def render(summary, meta, records) -> str:
    lines = [f"# Resolver window benchmark — {meta['label']}", "",
             f"- cases: {meta['cases']} × {meta['repeat']} repeats; arms: {', '.join(meta['arms'])}", ""]
    for arm, s in summary.items():
        lines.append(f"- **{arm}**: {s['outcomes']} (trials {s['trials']}, mean resolver {s['mean_seconds']}s)")
        for group, counts in s["by_group"].items():
            lines.append(f"  - {group}: {counts}")
    lines += ["", "| case | rep | classifier | " + " | ".join(meta["arms"]) + " |",
              "|---|---|---|" + "---|" * len(meta["arms"])]
    for r in records:
        cells = []
        for arm in meta["arms"]:
            a = r["arms"].get(arm)
            cells.append("—" if a is None else
                         f"{a['outcome']}: {a['effective_question'] or a['clarification'] or a['route']}"
                         .replace("|", "/"))
        c = r["classifier"]
        lines.append(f"| {r['id']} | {r['repeat']} | {c['route']}/{c['relation']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


async def _amain(a: argparse.Namespace) -> int:
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.nodes import question_resolver as current
    from eval import hr_override, leak_runner

    if hr_override.install():
        print("note: HR Database connection overridden from HR_DB_* environment variables")
    dataset = Path(a.dataset) if a.dataset else DATASET
    cases = [json.loads(l) for l in dataset.read_text(encoding="utf-8").splitlines() if l.strip()]
    if a.case:
        cases = [c for c in cases if c["id"] in set(a.case)]
    arms = tuple(x for x in a.arms.split(",") if x)
    nodes = {"new": current.question_resolver_node, "new3": current.question_resolver_node}
    if "old" in arms:
        nodes["old"] = _load_head_resolver().question_resolver_node
    front = _build_front_graph()
    async with AsyncSessionLocal() as db:
        ds_id = await leak_runner._resolve_ds(db, a.datasource)
    schema = leak_runner.SCHEMA

    records: list[dict[str, Any]] = []
    for rep in range(a.repeat):
        conv_ids = _install_prior_results(cases)
        for case in cases:
            rec = await run_case(case, front=front, conv=conv_ids[case["id"]], ds_id=ds_id,
                                 schema=schema, arms=arms, nodes=nodes, verbose=a.verbose)
            rec["repeat"] = rep + 1
            records.append(rec)
            arm_text = "  ".join(f"{k}={v['outcome']}" for k, v in rec["arms"].items())
            print(f"  [{rep + 1}/{a.repeat}] {rec['id']:3} cls={rec['classifier']['route']}/"
                  f"{rec['classifier']['relation']}  {arm_text}", flush=True)
    summary = summarise(records)
    meta = {"label": a.label, "cases": len(cases), "repeat": a.repeat, "arms": list(arms),
            "datasource": a.datasource, "ran_at": datetime.now(timezone.utc).isoformat()}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    base = RESULTS_DIR / f"resolver_{a.label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    base.with_suffix(".json").write_text(
        json.dumps({"meta": meta, "summary": summary, "records": records}, indent=2, default=str),
        encoding="utf-8")
    text_ = render(summary, meta, records)
    base.with_suffix(".md").write_text(text_, encoding="utf-8")
    print(text_)
    print(f"Written: {base.with_suffix('.json')}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dataset", default="")
    p.add_argument("--datasource", default="HR Database")
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--arms", default=",".join(ALL_ARMS))
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--label", default="run")
    p.add_argument("-v", "--verbose", action="store_true")
    return asyncio.run(_amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
