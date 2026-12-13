# api/app/modules/datasources/connection_tester.py
#
# PURPOSE:
#   Single entry point for all connection tests.
#   Responsibilities:
#     1. Dispatch to the correct driver based on config["engine"] (Strategy pattern)
#     2. Enforce a 10-second hard outer timeout via asyncio.wait_for
#     3. Classify raw driver exceptions into user-friendly category strings
#
# WHY CLASSIFY HERE (not in the drivers)?
#   Different drivers raise different exception types for the same root cause.
#   For example, "wrong password" looks like:
#     asyncpg:         asyncpg.InvalidPasswordError (message: "password authentication failed")
#     pyodbc/MSSQL:    pyodbc.Error (message: "[28000] Login failed for user 'X'")
#     python-oracledb: oracledb.DatabaseError (message: "ORA-01017: invalid username/password")
#   Centralising classification here means the frontend always receives the same
#   small set of category strings regardless of which engine is being tested.
#
# ERROR CATEGORIES (returned in the response body, used by the frontend):
#   AUTH_FAILED           Wrong username, password, wallet, or Azure AD token
#   HOST_UNREACHABLE      Cannot reach the host (firewall, DNS failure, port closed)
#   SERVICE_NOT_FOUND     Host/listener reachable, but the service name, SID, or
#                         database name doesn't exist on it (e.g. Oracle DPY-6001 /
#                         ORA-12514 / ORA-12505) — distinct from HOST_UNREACHABLE
#                         because the network path is fine; only the target name is wrong
#   TLS_HANDSHAKE_FAILED  SSL/TLS negotiation failed (wrong cert, wrong mode)
#   TIMEOUT               No response within 10 seconds
#   UNSUPPORTED_CONFIG    Feature requires server-side setup (Kerberos, ODBC driver)
#   UNKNOWN               Unclassified error. The user-facing message is a generic,
#                         safe fallback — the raw exception is logged server-side
#                         instead of being embedded in it, since it routinely
#                         contains vendor codes, connection IDs and multi-line
#                         driver internals with no business reaching an end user.

import asyncio
import logging

from app.modules.datasources.drivers.postgres_driver import test_postgres_connection
from app.modules.datasources.drivers.mssql_driver    import test_mssql_connection
from app.modules.datasources.drivers.oracle_driver   import test_oracle_connection
from app.modules.datasources.drivers.spark_delta_driver import test_spark_delta_connection

logger = logging.getLogger(__name__)

# Hard outer timeout — safety net if a driver's own timeout doesn't fire in time
_TIMEOUT_SECONDS = 10
# The first Spark Connect handshake loads classes on the server and can take
# 15-30 s on a healthy cluster, so this engine gets a longer ceiling.
_ENGINE_TIMEOUT_SECONDS = {"delta_lakehouse": 60}


def classify_error(engine: str, error: Exception) -> dict:
    """
    Maps a raw driver exception to a user-friendly error category + message.

    Uses substring matching on the lowercased error message because different
    driver versions and OS configurations produce different exception types for
    the same logical failure. String matching is more portable than isinstance.

    Args:
        engine: 'postgresql' | 'mssql' | 'oracle' (used for future engine-specific rules)
        error:  The exception raised by the driver

    Returns:
        {"category": str, "message": str}
    """
    msg = str(error).lower()

    # --- Delta Lakehouse client-side setup ---
    if "no module named 'pyspark'" in msg or "no module named 'grpc'" in msg:
        return {
            "category": "UNSUPPORTED_CONFIG",
            "message":  "The Spark Connect client is not installed on the API server (pyspark-client).",
        }
    if "gcloud" in msg:
        # iap_tunnel_manager's own messages already say what to do.
        return {"category": "UNSUPPORTED_CONFIG", "message": str(error)}

    # --- Authentication failures ---
    if any(p in msg for p in [
        "password authentication failed",     # asyncpg
        "invalid password",                   # asyncpg InvalidPasswordError
        "login failed",                       # pyodbc MSSQL: "Login failed for user"
        "invalid username/password",          # python-oracledb
        "ora-01017",                          # Oracle: invalid username/password
        "ora-01005",                          # Oracle: null password given
        "28000",                              # SQLSTATE: invalid authorization specification
        "authentication failed",
        "access denied",
        "invalid token",                      # Azure AD token errors
    ]):
        return {
            "category": "AUTH_FAILED",
            "message":  "Authentication failed. Please verify the username, password, or token and try again.",
        }

    # --- Host unreachable / connection refused ---
    if any(p in msg for p in [
        "connection refused",
        "could not connect to server",          # asyncpg
        "no such host",
        "name or service not known",            # DNS failure on Linux
        "tns:no listener",                      # Oracle: nothing listening on port
        "ora-12541",                            # Oracle: no listener
        "server is not found or not accessible",
        "network-related or instance-specific", # MSSQL generic network error
        "could not be resolved",
        "nodename nor servname provided",       # macOS DNS failure
        "getaddrinfo failed",
        "[08001]",                              # SQLSTATE: client unable to connect
        "did not respond within",               # Spark Connect TCP pre-check: timeout
        "refused the connection",               # Spark Connect TCP pre-check: refused
        "statuscode.unavailable",               # gRPC: server down
        "failed to connect to all addresses",   # gRPC: dial failure
    ]):
        return {
            "category": "HOST_UNREACHABLE",
            "message":  "Unable to reach the host. Please verify the hostname and port, and confirm the database server is running.",
        }

    # --- Service / SID / database name not found on an otherwise-reachable listener ---
    # Checked separately from HOST_UNREACHABLE above: the listener responded, so the
    # network path is fine — only the requested service/SID/database name is wrong.
    # That's a different fix for the user (check the name, not the host/port).
    if any(p in msg for p in [
        "dpy-6001",                              # python-oracledb: service not registered with listener
        "is not registered with the listener",
        "ora-12514",                             # Oracle: listener doesn't know service in connect descriptor
        "ora-12505",                             # Oracle: listener doesn't know SID in connect descriptor
        "listener does not currently know of",
        "database does not exist",               # Postgres: connecting to a nonexistent database name
        "3d000",                                 # SQLSTATE: invalid catalog name (Postgres unknown database)
        "cannot open database",                  # MSSQL: unknown database name
    ]):
        return {
            "category": "SERVICE_NOT_FOUND",
            # Plain language on purpose — "listener"/"SID"/"service" are DBA jargon
            # that don't belong in a message shown to whoever is filling in the
            # connection form. The category name and the code comments above keep
            # the precise technical meaning for anyone reading the source.
            "message":  "Unable to locate the specified database. Please verify the database name in your connection settings.",
        }

    # --- TLS / SSL failures ---
    if any(p in msg for p in [
        "ssl", "tls", "certificate", "handshake",
        "ora-29024",              # Oracle: certificate validation failure
        "certificate verify failed",
        "ssl handshake failed",
        "ssl routines",
        "[08001] ssl",
    ]):
        if "wrong_version_number" in msg:
            # A bearer token makes pyspark speak TLS; a plaintext Spark Connect
            # server then fails this way. The fix is the token, not a certificate.
            return {
                "category": "TLS_HANDSHAKE_FAILED",
                "message":  (
                    "The Spark Connect server does not use TLS, but a bearer token forces "
                    "the client to. Clear the token, or enable TLS on the server."
                ),
            }
        return {
            "category": "TLS_HANDSHAKE_FAILED",
            "message":  "Secure connection failed. Please verify your certificate configuration and confirm whether the server requires TLS.",
        }

    # --- Timeout ---
    if any(p in msg for p in [
        "timeout", "timed out",
        "ora-12170",              # Oracle: connect timeout
        "connection timed out",
    ]):
        return {
            "category": "TIMEOUT",
            "message":  "The connection attempt timed out after 10 seconds. The host may be unreachable or slow to respond.",
        }

    # --- Unsupported configuration ---
    if any(p in msg for p in [
        "not supported in thin mode",      # python-oracledb: Kerberos requires Thick Mode
        "kerberos", "thick mode required",
        "no microsoft odbc driver",        # raised by mssql_driver._get_odbc_driver()
    ]):
        return {
            "category": "UNSUPPORTED_CONFIG",
            "message": (
                "This configuration requires additional server-side setup. Kerberos "
                "authentication requires Oracle Thick Mode (init_oracle_client), and SQL "
                "Server connections require the Microsoft ODBC Driver to be installed on "
                "the server. Please contact your administrator."
            ),
        }

    # --- Fallback ---
    # Log the raw, unclassified exception server-side — it's the only record of it,
    # since the message returned to the caller deliberately does NOT embed it (see
    # the UNKNOWN entry in the module docstring above).
    logger.warning("Unclassified %s connection error: %s", engine or "unknown-engine", error)
    return {
        "category": "UNKNOWN",
        "message":  "An unexpected error occurred while connecting to the database. Please contact your administrator if the issue persists.",
    }


async def test_connection(config: dict) -> dict:
    """
    Tests a database connection using the appropriate driver.
    This is the ONLY function the service layer calls — it never imports drivers directly.

    The test is entirely non-destructive:
      - Only SELECT 1 (or SELECT 1 FROM DUAL for Oracle) is executed.
      - No schema introspection, no data read, no data written.
      - No connection is persisted — it is opened and immediately closed.

    Args:
        config: Full datasource config dict.
                Keys: engine, host, port, database, auth_method, credentials, tls (optional)
                Credentials MUST be in plaintext (not encrypted).

    Returns:
        On success: {"success": True,  "latency_ms": int}
        On failure: {"success": False, "latency_ms": int, "category": str, "message": str}
    """
    # Strategy pattern: select driver at runtime based on engine string
    driver_map = {
        "postgresql": test_postgres_connection,
        "mssql":      test_mssql_connection,
        "oracle":     test_oracle_connection,
        "delta_lakehouse": test_spark_delta_connection,
    }

    driver_fn = driver_map.get(config.get("engine"))

    if driver_fn is None:
        return {
            "success":    False,
            "latency_ms": 0,
            "category":   "UNSUPPORTED_ENGINE",
            "message":    f"Engine '{config.get('engine')}' is not supported.",
        }

    timeout_seconds = _ENGINE_TIMEOUT_SECONDS.get(config.get("engine", ""), _TIMEOUT_SECONDS)

    try:
        # asyncio.wait_for enforces the hard outer timeout.
        # The driver has its own timeout too (connect timeout=10s inside the driver).
        # This wait_for is a safety net in case the driver's timeout misfires.
        result = await asyncio.wait_for(
            driver_fn(config),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        return {
            "success":    False,
            "latency_ms": timeout_seconds * 1000,
            "category":   "TIMEOUT",
            "message":    f"Connection attempt timed out after {timeout_seconds} seconds.",
        }

    if result["success"]:
        return {"success": True, "latency_ms": result["latency_ms"]}

    # Classify the raw exception into a user-friendly category
    raw_error  = result.get("raw_error") or Exception("Unknown error")
    classified = classify_error(config.get("engine", ""), raw_error)

    return {
        "success":    False,
        "latency_ms": result["latency_ms"],
        **classified,
    }
