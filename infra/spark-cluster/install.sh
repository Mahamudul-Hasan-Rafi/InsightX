#!/usr/bin/env bash
# Run on a node from the kit folder: ./install.sh <node-ip>. Needs IXSPARK_SECRET (same value on all nodes).
# Downloads into $BASE only, verifies SHA-512, never touches other software. Does not start anything.
set -euo pipefail
cd "$(dirname "$0")"; set -a; . "nodes/$1.env"; set +a
: "${IXSPARK_SECRET:?set IXSPARK_SECRET}"
mkdir -p "$BASE"/{conf,dl,data/{nn,dn,logs,work,local,tmp,ivy,home,metastore}}
get() { # name url-dir
  [ -f "dl.$1.ok" ] && return; local f="$BASE/dl/$1"
  curl -fsSL --retry 3 -o "$f" "$2/$1" && curl -fsSL -o "$f.sha512" "$2/$1.sha512"
  want=$(tr -d '\n ' < "$f.sha512" | grep -oiE '[0-9a-f]{128}' | head -1 | tr A-F a-f); have=$(sha512sum "$f" | cut -d' ' -f1)
  [ -n "$want" ] && [ "$want" = "$have" ] || { echo "CHECKSUM MISMATCH $1"; exit 1; }; echo "verified $1"
}
A=https://archive.apache.org/dist
[ -x "$BASE/hadoop/bin/hdfs" ] || { get hadoop-3.4.2-lean.tar.gz $A/hadoop/common/hadoop-3.4.2; mkdir -p "$BASE/hadoop"; tar xzf "$BASE/dl/hadoop-3.4.2-lean.tar.gz" -C "$BASE/hadoop" --strip-components=1; }
[ -x "$BASE/spark/bin/spark-class" ] || { get spark-4.1.2-bin-hadoop3.tgz $A/spark/spark-4.1.2; mkdir -p "$BASE/spark"; tar xzf "$BASE/dl/spark-4.1.2-bin-hadoop3.tgz" -C "$BASE/spark" --strip-components=1; }
rm -f "$BASE"/dl/*.t*gz
cp conf/* "$BASE/conf/"; printf 'spark.authenticate.secret %s\n' "$IXSPARK_SECRET" >> "$BASE/conf/spark-defaults.conf"
cp compose.yml "$BASE/compose.yml"; cp "nodes/$1.env" "$BASE/.env"
# Hadoop counts everyone else's files against du.reserved, so reserve = those files now + the space to keep free.
used=$(df -B1 --output=used "$BASE" | tail -1); mine=$(du -sB1 "$BASE/data/dn" | cut -f1)
printf 'HDFS_RESERVED_BYTES=%s\n' $((used - mine + HDFS_KEEP_FREE_BYTES)) >> "$BASE/.env"
[ "$(id -u)" = 0 ] && chown -R 1000:1000 "$BASE/data" "$BASE/conf"
chmod 600 "$BASE/conf/spark-defaults.conf"
docker pull -q eclipse-temurin:17-jre; (cd "$BASE" && docker compose config -q) && echo "installed in $BASE"; du -sh "$BASE"; df -h "$BASE" | tail -1
