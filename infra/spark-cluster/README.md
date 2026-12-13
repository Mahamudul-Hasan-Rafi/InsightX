# InsightX research cluster: Spark, HDFS and Delta Lake

Three-node cluster for running InsightX's benchmark queries on Spark. Set up on 12 December 2026.

> **No login is required.** Anyone on the office network can query Spark Connect and read or delete files in HDFS.
> Use public benchmark data only. Never load customer or bank data.

## 1. Overview

| Server | Runs | Spark cores | Executor memory | Installed in |
|---|---|---|---|---|
| `10.11.200.37` | Spark master, Spark Connect (driver), NameNode, DataNode, worker | 4 | 3 GB | `/opt/insightx-spark` |
| `10.11.204.205` | DataNode, worker | 4 | 3 GB | `/u02/insightx-spark` |
| `10.11.204.203` | DataNode, worker | 4 | 3 GB | `/u01/insightx-spark` |

Versions: Spark 4.1.2 (Scala 2.13), Delta Lake 4.4.1, Hadoop 3.4.2, Java 17.

- **The driver runs inside the cluster.** Clients send queries to Spark Connect on `10.11.200.37`.
- **HDFS keeps 3 copies of each file**, one per server, so reads are local and only shuffles use the network.
- **Everything runs in Docker** in containers named `ixspark-*`, with memory limits. If a server runs out of memory, Linux is told to stop these containers before other services.
- **Other installs are separate.** The older Hadoop and Spark folders on these servers (such as `/opt/hadoop` on `10.11.200.37`) are not part of this cluster.

## 2. Connect

Your computer must be on the office network or company VPN.

| What | Address |
|---|---|
| Spark Connect | `sc://10.11.200.37:15002` |
| Spark cluster status | `http://10.11.200.37:18081` |
| Running queries and plans | `http://10.11.200.37:14040` |
| HDFS status and file browser | `http://10.11.200.37:9870` |

In a new Python virtual environment (it can conflict with an existing `pyspark`; Java is not needed):

```
pip install "pyspark-client==4.1.2"
```

```python
from pyspark.sql import SparkSession

spark = SparkSession.builder.remote("sc://10.11.200.37:15002").getOrCreate()
spark.sql("CREATE DATABASE IF NOT EXISTS demo")
spark.sql("CREATE TABLE demo.t USING delta AS SELECT id, id % 10 AS k FROM range(1000)")
spark.sql("SELECT k, count(*) FROM demo.t GROUP BY k").show()
```

Each session has its own SQL settings. Use `.create()` instead of `.getOrCreate()` to open a separate session, for example to give two concurrent queries different `spark.sql.shuffle.partitions` values.

All sessions share one 4 GB driver. Aggregate or limit results instead of collecting large tables.

## 3. Start, stop and check

Run these on each server, in its install folder from section 1.

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Stop, keeping all data | `docker compose down` |
| Check | `docker compose ps` |
| Logs | `docker logs --tail 100 ixspark-connect` (or another container name) |

Start `10.11.200.37` first and stop it last. The containers start again after a reboot unless they were stopped.

**Stop the cluster when it is not in use.** Executors hold their memory even when idle, and these servers also run other teams' services.

Check HDFS from `10.11.200.37`:

```
docker exec ixspark-namenode /opt/hadoop/bin/hdfs dfsadmin -report
```

## 4. Install or rebuild

The setup files are in `infra/spark-cluster/`.

| File | Purpose |
|---|---|
| `compose.yml` | The containers, shared by all servers |
| `nodes/<ip>.env` | Cores, memory, install folder and disk reserve for each server |
| `conf/` | Spark and HDFS settings |
| `install.sh` | Downloads Spark and Hadoop, verifies their checksums and copies the settings |

Requirements: Docker with Compose v2, internet access, about 2 GB of disk plus data, and a user with ID 1000 or root.

1. Generate one secret with `openssl rand -hex 32`. Use the same value on every server and do not commit it.
2. Copy `infra/spark-cluster/` to each server.
3. On each server, run `IXSPARK_SECRET=<secret> bash install.sh <that server's IP>`.
4. Start the cluster as described in section 3.

To change a setting, edit the files in `infra/spark-cluster/`, repeat steps 2 and 3 on every server with the same secret, then run `docker compose up -d --force-recreate`. The existing secret is in `conf/spark-defaults.conf` in each install folder, readable only by its owner and root.

To add a server, create `nodes/<ip>.env` with `COMPOSE_PROFILES=worker`. All executors are the same size, so a server with less than 3 GB for Spark gets none.

## 5. Ports

| Port | Service | Servers |
|---|---|---|
| 15002 | Spark Connect | `.37` |
| 17077, 18081 | Spark master, status page | `.37` |
| 17078, 14040 | Driver, query page | `.37` |
| 17079, 18082 | Worker, status page | All |
| 17100-17164 | Data exchange between executors | All |
| 8020, 9870 | NameNode, status page | `.37` |
| 9864, 9866, 9867 | DataNode | All |

## 6. Measured performance

Measured on 12 December 2026, with other services running. Each figure comes from 10 runs after 2 warm-up runs, on 30 million rows. Variation is the coefficient of variation (CV).

| Setup | Shuffle join | Variation | Scan and aggregate | Variation |
|---|---|---|---|---|
| **This cluster, 12 cores** (first set) | 10.22 s | 3.8% | 1.78 s | 10.4% |
| **This cluster, 12 cores** (second set) | 9.78 s | 6.8% | 1.64 s | 9.1% |
| Earlier cluster with `10.11.200.99`, 20 cores (first set) | 17.56 s | 5.5% | 1.83 s | 20.9% |
| Earlier cluster with `10.11.200.99`, 20 cores (second set) | 17.35 s | 3.1% | 1.96 s | 21.0% |

`10.11.200.99` was replaced because its network port runs at 100 Mbit/s and other teams use it heavily. The current servers reach 820 to 930 Mbit/s between each other.

Do not rely on single runs. Alternate the variants being compared, repeat many times, and report the spread.

## 7. Known limits

- **HDFS holds about 20 GB of data at 3 copies**, limited by the disk on `10.11.204.203`. The rest of each disk is reserved for other services. Rerun `install.sh` to recalculate the reserve if disk use changes a lot.
- **`10.11.200.37` is a single point of failure** for the master, driver and NameNode.
- **The table catalog supports one Spark Connect service at a time**, because it uses an embedded Derby database.
- **The clock on `10.11.204.205` is about 31 minutes slow**, so its log times do not match the others.
- **Memory on `10.11.204.203` is the tightest**, at about 1.2 GB free while queries run.
- **Some services were stopped to free memory.** They start again after a reboot, except Oracle, which had no start-up service when this was written. See section 10.

## 8. Troubleshooting

| Problem | What to do |
|---|---|
| Cannot connect to port 15002 | Check that you are on the office network, then run `docker logs ixspark-connect` on `.37` |
| "Initial job has not accepted any resources" | Open the Spark status page and check that 3 workers are alive. Restart any that are missing |
| A worker keeps retrying the master | Check that the secret is the same on every server |
| `INVALID_DRIVER_MEMORY` | `SPARK_DAEMON_MEMORY` for `connect` in `compose.yml` sets the driver memory. Keep it at 4g |
| Shuffle errors or lost executors | Check free memory with `free -m`, then reduce the data size or raise `spark.sql.shuffle.partitions` |
| Spark Connect restarts a few times after a full start | Normal. HDFS is read-only ("safe mode") for up to a minute, and Spark Connect retries until it is ready |

## 9. Remove the cluster

**This permanently deletes all tables and HDFS data.** On each server, in the install folder:

```
docker compose down
```

Then check the path carefully and delete that server's `insightx-spark` folder.

## 10. Services stopped for this cluster

Stopped on 12 December 2026. Stop the Spark cluster before starting these again, because they need the same memory.

| Server | Service | Start again with (as root) |
|---|---|---|
| `10.11.200.37` | Kafka and Kafka Connect | `systemctl start kafka`, then `systemctl start kafka-connect` |
| `10.11.200.37` | Oracle database `ORCLCDB` | See below |
| `10.11.204.203` | Metabase | `systemctl start metabase` |

This Kafka server is one of three in a shared cluster with `10.11.205.206` and `10.11.200.99`. The one on `10.11.200.99` was already out of sync, so **the whole Kafka cluster is unavailable until this one is started**. The CUIN dev and QC data feeds use it.

To start Oracle:

```
su - oracle
export ORACLE_HOME=/opt/oracle/product/19c/dbhome_1 ORACLE_SID=ORCLCDB
$ORACLE_HOME/bin/lsnrctl start
echo startup | $ORACLE_HOME/bin/sqlplus / as sysdba
```

## 11. Research metadata database

InsightX's own data for this research (datasources, annotations, the PostgreSQL benchmark schemas) is
in a separate database, not in the team's shared `insightx_meta`.

| Item | Value |
|---|---|
| Address | `10.11.200.99:5437`, database `insightx_research`, user `insightx_app` |
| Container | `insightx-research-db` (PostgreSQL 17, image `insightx-postgres`, 4 GB memory limit) |
| Folder on `.99` | `/home/era/insightx-research-db` (compose file; passwords in `.env`, owner-only) |
| Backup | `backup/insightx_meta_before_cleanup` in that folder: the shared database on 2026-12-13, before the five benchmark datasources were removed from it |

Start or stop it with `docker compose up -d` or `docker compose stop` in that folder. After pulling new
code, run `alembic upgrade head` from `api/`; check first that `DATABASE_URL` is this database.
The backup leaves out the Apache AGE join graph, which the app rebuilds from `table_relationships`.
