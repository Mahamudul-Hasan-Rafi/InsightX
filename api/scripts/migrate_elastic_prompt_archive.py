"""
scripts/migrate_elastic_prompt_archive.py
─────────────────────────────────────────
Copy every document of the LLM prompt archive data stream from one cluster
to another, unchanged: same `_id` (the LangChain run id), same `@timestamp`
and source. Re-runnable — a document already present is a 409 conflict on
`create` and is counted as "already there", never duplicated.

Run AFTER scripts/setup_elastic_prompt_archive.py has prepared the target
(template, ILM, writer role/user), so the copies land in a correctly mapped
data stream:

    cd api
    SRC_ES_PASSWORD=... DST_ES_PASSWORD=... python -m scripts.migrate_elastic_prompt_archive \
        --src https://OLD_HOST:9200 --src-ca old-ca.crt \
        --dst https://10.11.200.99:9200  --dst-ca certs/elasticsearch-http-ca.crt

Both connections use the `elastic` superuser of their cluster (reading the
source needs more than the app's append-only writer can do). Ends by
comparing document counts and every `_id`, and exits non-zero on a mismatch.
"""
from __future__ import annotations

import argparse
import os
import sys

from elasticsearch import Elasticsearch, helpers


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True)
    ap.add_argument("--src-ca", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--dst-ca", required=True)
    ap.add_argument("--data-stream", default="insightx-llm-prompts")
    args = ap.parse_args()

    src = Elasticsearch(args.src, basic_auth=("elastic", os.environ["SRC_ES_PASSWORD"]),
                        ca_certs=args.src_ca, request_timeout=120)
    dst = Elasticsearch(args.dst, basic_auth=("elastic", os.environ["DST_ES_PASSWORD"]),
                        ca_certs=args.dst_ca, request_timeout=120)
    ds = args.data_stream
    src.indices.refresh(index=ds)
    total = src.count(index=ds)["count"]
    print(f"source {args.src}/{ds}: {total} documents")

    def actions():
        # scan = scroll over everything, in index order; _source is copied as-is.
        for hit in helpers.scan(src, index=ds, query={"query": {"match_all": {}}},
                                size=200, preserve_order=False):
            yield {"_op_type": "create", "_index": ds, "_id": hit["_id"], "_source": hit["_source"]}

    created = exists = failed = 0
    for ok, item in helpers.streaming_bulk(dst, actions(), chunk_size=100,
                                           raise_on_error=False, raise_on_exception=False,
                                           max_retries=3):
        status = (item.get("create") or {}).get("status")
        if ok:
            created += 1
        elif status == 409:
            exists += 1
        else:
            failed += 1
            print("FAILED:", str(item)[:300])
    print(f"created={created} already_there={exists} failed={failed}")

    dst.indices.refresh(index=ds)
    src_ids = {h["_id"] for h in helpers.scan(src, index=ds, query={"_source": False})}
    dst_ids = {h["_id"] for h in helpers.scan(dst, index=ds, query={"_source": False})}
    missing = src_ids - dst_ids
    print(f"verify: source ids={len(src_ids)} target ids={len(dst_ids)} missing_in_target={len(missing)}")
    return 1 if (failed or missing) else 0


if __name__ == "__main__":
    sys.exit(main())
