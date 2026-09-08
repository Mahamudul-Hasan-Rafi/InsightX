# infra/postgres/Dockerfile
#
# Custom PostgreSQL image for InsightX's metadata DB: Apache AGE + pgvector +
# pgcrypto, required by api/database/migrations/001_create_datasources.sql
# (pgcrypto) and 003_create_nl_query.sql (vector, age), both replayed by
# Alembic's 0001_baseline revision on first boot.
#
# NO COMPILER, NO SOURCE BUILDS. First attempt at this image built both
# pgvector and AGE from source (git clone + make), which pulls in
# build-essential/postgresql-server-dev-* — a full C toolchain — just to
# produce a couple of .so files that are already published as prebuilt
# packages. On a throttled link that toolchain download alone can dominate
# the build for many minutes while doing essentially no CPU work. Fixed by:
#
#   1. Starting FROM the official Apache AGE image, which already has AGE
#      compiled in AND (because it's itself built on postgres:$PG_MAJOR-bookworm)
#      already has the PGDG apt repository (apt.postgresql.org) configured —
#      no repo setup needed on our side.
#   2. Installing pgvector via apt from that same PGDG repo
#      (`postgresql-$PG_MAJOR-pgvector`) instead of compiling it — a ~1MB
#      package install instead of a source build.
#
# pgcrypto needs no action at all — it ships inside the base postgres image's
# core install already.
#
# VERSION PINS BELOW — VERIFY BEFORE BUILDING. Apache AGE tags a full
# image per (Postgres major, AGE release) pair, e.g. release_PG17_1.6.0;
# check current tags at https://hub.docker.com/r/apache/age/tags before
# relying on this one, and check that the pgvector version pinned below is
# still present in the PGDG repo for PG_MAJOR.

ARG AGE_IMAGE_TAG=release_PG17_1.6.0
FROM apache/age:${AGE_IMAGE_TAG}

# Must match the Postgres major baked into AGE_IMAGE_TAG above — used only
# to name the pgvector apt package (postgresql-${PG_MAJOR}-pgvector).
ARG PG_MAJOR=17
# Pin to a specific PGDG package version for reproducibility (avoids a
# rebuild silently picking up a newer pgvector without anyone deciding to).
# Confirmed available in the PGDG repo as of this Dockerfile being written;
# re-verify if this pin ever fails to resolve.
ARG PGVECTOR_PACKAGE_VERSION=0.8.6

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        "postgresql-${PG_MAJOR}-pgvector=${PGVECTOR_PACKAGE_VERSION}*" \
    && rm -rf /var/lib/apt/lists/*

# The "$libdir/plugins/age.so" symlink Postgres requires for a non-superuser
# LOAD (see api/app/modules/nl_query/schema_graph.py's per-session
# `LOAD '$libdir/plugins/age';`, and 003_create_nl_query.sql's ag_catalog
# GRANTs to insightx_app) — this used to be a comment here claiming
# apache/age:release_PG17_1.6.0's own image build already provides it.
# Verified false: a fresh container from this image has age.so in
# $libdir but no plugins/ directory at all, so insightx_app's own AGE
# session calls failed at query time with "could not access file
# '$libdir/plugins/age': No such file or directory" and every NL-to-SQL
# query silently fell back to the flat table_relationships join-path
# lookup instead of the AGE-accelerated one. Creating it at BUILD time
# (not by hand in a running container) is required for a Docker
# deployment — a manual `docker exec` symlink lives only in that
# container's writable layer and is lost the moment the container is
# recreated (volume persistence doesn't cover it; only postgres_data is
# a volume, $libdir is image filesystem).
RUN PG_LIBDIR="$(pg_config --pkglibdir)" \
    && mkdir -p "${PG_LIBDIR}/plugins" \
    && ln -sf "${PG_LIBDIR}/age.so" "${PG_LIBDIR}/plugins/age.so"
