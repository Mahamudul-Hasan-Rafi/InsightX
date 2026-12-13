# api/app/core/engines_config.py
#
# Backend source of truth for datasource engine capabilities.

from typing import TypedDict


class EngineCapabilities(TypedDict):
    supported_auth_methods: list[str]


ENGINES: dict[str, EngineCapabilities] = {
    "postgresql": {
        "supported_auth_methods": ["password", "ldap"],
    },
    "oracle": {
        "supported_auth_methods": ["password", "wallet", "kerberos"],
    },
    "mssql": {
        "supported_auth_methods": ["password", "windows", "azure_ad"],
    },
    # Delta Lake tables behind a Spark Connect endpoint (sc://host:port).
    # The endpoint itself handles auth: open, or a bearer token.
    "delta_lakehouse": {
        "supported_auth_methods": ["spark_connect"],
    },
}
