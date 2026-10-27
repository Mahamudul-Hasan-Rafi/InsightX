"""
scripts/setup_elastic_prompt_archive.py
───────────────────────────────────────
One-time (idempotent) Elasticsearch setup for the LLM prompt archive
(app/core/prompt_archive.py). Run by an ADMIN with superuser credentials,
which are read from the environment and never stored:

    cd api
    ELASTIC_ADMIN_USER=elastic ELASTIC_ADMIN_PASSWORD=... \
        python -m scripts.setup_elastic_prompt_archive [--reset-writer-password]

It creates or updates:

  * ILM policy  `insightx-llm-prompts-30d` — daily rollover, DELETE after 30
    days (the same retention as Langfuse; Basic licence includes ILM).
  * Index template `insightx-llm-prompts` → a DATA STREAM of that name, with an
    explicit mapping (`dynamic: false`, so arbitrary metadata can never blow
    up the field count) and 0 replicas (single-node cluster stays green).
  * Role `insightx_llm_prompts_writer` — `create_doc` + `auto_configure` on
    that data stream ONLY. The app can append prompts and nothing else: it
    cannot read, update, delete or touch any other index.
  * User `insightx_llm_prompts` with that role. The password is generated
    here and printed ONCE (only on first creation, or with
    --reset-writer-password) for api/.env → ELASTIC_PROMPTS_PASSWORD.
  * Kibana data view "InsightX LLM prompts" (best-effort; skipped if Kibana is
    unreachable).

The application itself never holds superuser credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from base64 import b64encode
from pathlib import Path

from elasticsearch import Elasticsearch, NotFoundError

API_DIR = Path(__file__).resolve().parents[1]
DATA_STREAM = "insightx-llm-prompts"
POLICY = "insightx-llm-prompts-30d"
ROLE = "insightx_llm_prompts_writer"
WRITER = "insightx_llm_prompts"

# What one document holds — see app/core/prompt_archive.py::_document.
MAPPINGS = {
    "dynamic": False,
    "properties": {
        "@timestamp":      {"type": "date"},
        "environment":     {"type": "keyword"},
        "host":            {"type": "keyword"},
        "service":         {"type": "keyword"},
        "run_id":          {"type": "keyword"},
        "parent_run_id":   {"type": "keyword"},
        "trace_id":        {"type": "keyword"},
        "session_id":      {"type": "keyword"},
        "user_id":         {"type": "keyword"},
        "trace_name":      {"type": "keyword"},
        "tags":            {"type": "keyword"},
        "node":            {"type": "keyword"},
        "stage":           {"type": "keyword"},
        "call_name":       {"type": "keyword"},
        "stage_visit":     {"type": "integer"},
        "langgraph_step":  {"type": "integer"},
        "purpose":         {"type": "keyword"},
        "provider":        {"type": "keyword"},
        "model":           {"type": "keyword"},
        "temperature":     {"type": "float"},
        "max_tokens":      {"type": "integer"},
        "tools":           {"type": "keyword"},
        "message_count":   {"type": "integer"},
        "prompt_chars":    {"type": "integer"},
        "system_chars":    {"type": "integer"},
        "user_chars":      {"type": "integer"},
        "truncated":       {"type": "boolean"},
        # The full text — searchable.
        "system_prompt":   {"type": "text"},
        "user_prompt":     {"type": "text"},
        "prompt":          {"type": "text"},
        "messages": {"properties": {
            "role":    {"type": "keyword"},
            "content": {"type": "text"},
            "chars":   {"type": "integer"},
        }},
        # Call labels (prompt composition, retry counters …) — one field,
        # arbitrary keys, no mapping growth.
        "details":         {"type": "flattened"},
        # What the model returned (the document is written when the call ends).
        "outcome":         {"type": "keyword"},          # ok | error | cancelled | no_end_event
        "error":           {"type": "text"},
        "response":        {"type": "text"},
        "response_chars":  {"type": "integer"},
        "reasoning":       {"type": "text"},
        "reasoning_chars": {"type": "integer"},
        "response_truncated": {"type": "boolean"},
        "finish_reason":   {"type": "keyword"},
        "latency_ms":      {"type": "integer"},
        "input_tokens":    {"type": "integer"},
        "output_tokens":   {"type": "integer"},
        "total_tokens":    {"type": "integer"},
        "cached_tokens":   {"type": "integer"},
        "cost_usd":        {"type": "double"},
    },
}


def _kibana_data_view(kibana_url: str, user: str, password: str) -> str:
    body = json.dumps({"data_view": {
        "id": DATA_STREAM, "title": f"{DATA_STREAM}*", "name": "InsightX LLM prompts",
        "timeFieldName": "@timestamp"}, "override": True}).encode()
    req = urllib.request.Request(
        kibana_url.rstrip("/") + "/api/data_views/data_view", data=body, method="POST",
        headers={"Content-Type": "application/json", "kbn-xsrf": "true",
                 "Authorization": "Basic " + b64encode(f"{user}:{password}".encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return f"created/updated (HTTP {resp.status})"
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}: {exc.read()[:200]!r}"
    except Exception as exc:  # Kibana is a convenience, never a requirement
        return f"skipped ({type(exc).__name__}: {exc})"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("ELASTIC_PROMPTS_URL", "https://10.11.200.99:9200"))
    ap.add_argument("--ca-certs", default=str(API_DIR / "certs" / "elasticsearch-http-ca.crt"))
    ap.add_argument("--kibana-url", default=os.environ.get("KIBANA_URL", "http://10.11.200.99:5601"))
    ap.add_argument("--reset-writer-password", action="store_true")
    args = ap.parse_args()

    user = os.environ.get("ELASTIC_ADMIN_USER", "elastic")
    password = os.environ.get("ELASTIC_ADMIN_PASSWORD")
    if not password:
        print("Set ELASTIC_ADMIN_PASSWORD (superuser) in the environment.", file=sys.stderr)
        return 2
    es = Elasticsearch(args.url, basic_auth=(user, password), ca_certs=args.ca_certs, request_timeout=30)
    print("cluster:", es.info()["cluster_name"], es.info()["version"]["number"])

    es.ilm.put_lifecycle(name=POLICY, policy={"phases": {
        "hot": {"actions": {"rollover": {"max_age": "1d", "max_primary_shard_size": "10gb"}}},
        "delete": {"min_age": "30d", "actions": {"delete": {}}},
    }})
    print("ILM policy:", POLICY, "(rollover 1d, delete after 30d)")

    es.indices.put_index_template(
        name=DATA_STREAM, index_patterns=[f"{DATA_STREAM}*"], data_stream={}, priority=500,
        template={"settings": {"number_of_shards": 1, "number_of_replicas": 0,
                               "index.lifecycle.name": POLICY, "index.codec": "best_compression"},
                  "mappings": MAPPINGS},
        meta={"owner": "InsightX", "purpose": "full-text archive of LLM inputs and replies (app/core/prompt_archive.py)"})
    print("index template:", DATA_STREAM, "→ data stream")

    es.security.put_role(name=ROLE, indices=[{
        "names": [f"{DATA_STREAM}*"], "privileges": ["create_doc", "auto_configure"]}],
        metadata={"owner": "InsightX"})
    print("role:", ROLE, "(create_doc + auto_configure on the data stream only)")

    try:
        es.security.get_user(username=WRITER)
        exists = True
    except NotFoundError:
        exists = False
    if not exists or args.reset_writer_password:
        writer_password = secrets.token_urlsafe(24)
        es.security.put_user(username=WRITER, password=writer_password, roles=[ROLE],
                             full_name="InsightX LLM prompt archive writer")
        print(f"user: {WRITER} {'created' if not exists else 'password reset'}")
        print(f"ELASTIC_PROMPTS_USERNAME={WRITER}")
        print(f"ELASTIC_PROMPTS_PASSWORD={writer_password}")
    else:
        es.security.put_user(username=WRITER, roles=[ROLE], full_name="InsightX LLM prompt archive writer")
        print(f"user: {WRITER} exists (password unchanged; --reset-writer-password to rotate)")

    print("kibana data view:", _kibana_data_view(args.kibana_url, user, password))
    return 0


if __name__ == "__main__":
    sys.exit(main())
