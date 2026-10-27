"""
tests/test_provider_pinning.py
───────────────────────────────
Pinning OpenRouter to one upstream provider, for eval determinism.

WHY IT EXISTS, MEASURED
───────────────────────
Ten IDENTICAL calls to openai/gpt-oss-120b at temperature 0 were served by FIVE
distinct upstreams and produced FOUR distinct completions:

    CoreWeave x3, DekaLLM, AkashML, DeepInfra  -> identical consensus answer
    Novita x2                                  -> different, BOTH times
    (unreported) x1                            -> different column alias

The divergence is reproducible per provider rather than random, which is the
signature of a different inference stack, not GPU batch noise. With the provider
pinned, the same ten calls produced ONE distinct completion.

The variation shapes matter because they map onto real eval outcomes: a changed
column alias is what produces FAIL_COLUMNS, and EXTRACT(YEAR ...) in place of a
date range is the kind of predicate swap that flips FAIL_ROWS on a column with a
time component.

WHAT THESE TESTS PROTECT
────────────────────────
1. Unset is today's behaviour exactly — no routing key at all.
2. extra_body is MERGED, never replaced. The dict already carries
   {"usage": {"include": True}}, which is what makes OpenRouter report its own
   authoritative cost; replacing it silently reverts every cost figure to an
   estimate, which is a bug this file has already had once.
3. It is NOT the provider.require_parameters capability filter that
   llm_factory warns about — that one matched no provider and 404'd every
   request. Regression-guarding the distinction because the two live in the
   same JSON object.
"""
from __future__ import annotations

import inspect

from app.core import llm_factory
from app.core.config import settings


def test_pinning_is_unset_by_default():
    """
    Production must keep provider fallbacks. allow_fallbacks=false turns a
    single provider outage into a hard failure on every question, so this is an
    eval-harness switch and nothing else.

    Asserts the SHIPPED DEFAULT, not the value of the live `settings` object.
    `settings` loads .env, and a checkout that is mid-measurement legitimately
    has OPENROUTER_PINNED_PROVIDER set there — reading it here made the test
    fail on exactly the machine the feature was built for, which says nothing
    about whether the default is safe.
    """
    from app.core.config import Settings
    assert Settings.model_fields["openrouter_pinned_provider"].default is None
    assert Settings.model_fields["openrouter_pinned_models"].default == ""


def test_the_routing_object_is_only_added_when_pinned():
    src = inspect.getsource(llm_factory)
    # The decision moved into pin_applies_to() so it can be unit-tested and so
    # the pin can be scoped to the models it was validated for — see
    # tests/test_context_audit_2026_10_23.py. The guard itself is unchanged.
    assert "if pin_applies_to(model_name):" in src
    assert "if not settings.openrouter_pinned_provider:" in src


def test_pinning_merges_extra_body_rather_than_replacing_it():
    """
    The cost-reporting flag must survive. Asserted on the source because the
    kwargs dict is built inside a function that needs a live tenant config to
    call, and the merge is a textual property of the assignment.
    """
    src = inspect.getsource(llm_factory)
    block = src[src.index("if pin_applies_to(model_name):"):]
    block = block[:block.index("if num_predict is not None:")]
    assert '**kwargs.get("extra_body", {})' in block, "extra_body is replaced, not merged"
    assert '"allow_fallbacks": False' in block
    assert '"order": [settings.openrouter_pinned_provider]' in block


def test_require_parameters_is_still_not_used_anywhere():
    """
    llm_factory's own comment records that provider.require_parameters made NO
    provider qualify and 404'd every request. Pinning adds a sibling key in the
    same object, so this guards against the wrong one coming back with it.
    """
    src = inspect.getsource(llm_factory)
    assert "require_parameters" in src, "the warning comment should still be here"
    assert '"require_parameters": True' not in src
    assert "'require_parameters': True" not in src


def test_the_cost_reporting_flag_is_still_set_unconditionally():
    """
    Independent of pinning: usage.include is what makes OpenRouter return its
    own authoritative cost instead of us estimating from the catalog.
    """
    src = inspect.getsource(llm_factory)
    assert '"extra_body": {"usage": {"include": True}}' in src


def test_the_num_predict_branch_also_merges_so_pinning_survives_it():
    """
    Both branches assign kwargs["extra_body"]. The num_predict one runs AFTER
    pinning, so if it replaced the dict it would drop the routing object for
    every call that passes num_predict — which is nearly every real call.
    """
    src = inspect.getsource(llm_factory)
    tail = src[src.index("if num_predict is not None:"):]
    start = tail.index('kwargs["extra_body"] = {')
    # A fixed window, NOT a cut at the first '}': the merge expression itself
    # contains '{}', so slicing on the first brace lands inside it and the
    # assertion can never see the text it is looking for.
    assign = tail[start:start + 300]
    assert '**kwargs.get("extra_body", {})' in assign
