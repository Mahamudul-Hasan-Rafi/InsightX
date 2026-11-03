"""
api/app/core/clearance.py

Data clearance — what a caller is permitted to SEE, as opposed to what they are
permitted to reach.

WHY THIS IS A SEPARATE CONCEPT FROM THE OTHER GUARDS
────────────────────────────────────────────────────
`guards.py` answers "may this caller use this datasource / this table".
Clearance answers "may this caller read the columns classified as sensitive".
`guards.get_data_clearance()` produces it; the NL-query pipeline consumes it.

PER-DATASOURCE COLUMN ROLES (2026-11-01)
────────────────────────────────────────
Each datasource has exactly TWO column roles, whatever its number of columns,
created for every datasource by keycloak_roles.py (startup + datasource
creation), alongside its table roles:

  {datasource_name}:column:confidential:read
  {datasource_name}:column:restricted:read

A column's sensitivity level decides which role unlocks it:

  unclassified / public / internal   no role needed — always readable
  confidential  (or pii_flag=true)   values MASKED unless the caller holds
                                     {ds}:column:confidential:read
  restricted                         HIDDEN from the model's context and
                                     REFUSED if named in SQL, unless the caller
                                     holds {ds}:column:restricted:read — which
                                     then makes the column fully readable

Each role unlocks its own level completely; neither implies the other. A
restricted column that is also PII-flagged counts as restricted, so the
restricted role alone reads it.

`insightx-admin` holds full clearance on every datasource, the same bypass
table roles have. That reversed the earlier rule ("administering the platform
is not clearance to read data") at the product owner's decision on 2026-11-01.

The datasource is part of the role name, so a grant on one datasource never
unlocks columns of another. The old global roles `data:confidential:read` /
`data:restricted:read` are no longer read.

Absent identity means NO clearance. An external API key carries no Keycloak
roles at all, so it gets the strictest treatment — the opposite default from
`allowed_tables`, where `None` means unrestricted. The asymmetry is
deliberate: a missing identity should never widen what is visible.
"""
from __future__ import annotations

from typing import Any, Optional

# The two levels that carry a role, in the order roles are created.
COLUMN_LEVEL_CONFIDENTIAL = "confidential"
COLUMN_LEVEL_RESTRICTED = "restricted"
COLUMN_CLEARANCE_LEVELS = (COLUMN_LEVEL_CONFIDENTIAL, COLUMN_LEVEL_RESTRICTED)


def column_clearance_role(datasource_name: str, level: str) -> str:
    """
    The Keycloak client role that unlocks one sensitivity level on one
    datasource, e.g. "ERA HR DB:column:confidential:read".

    The ONE place the role name is spelled: guards.py reads it, keycloak_roles.py
    creates and deletes it, so the two can never disagree.
    """
    if level not in COLUMN_CLEARANCE_LEVELS:
        raise ValueError(f"unknown column clearance level: {level!r}")
    return f"{datasource_name}:column:{level}:read"


def column_clearance_roles(datasource_name: str) -> dict[str, str]:
    """Both roles of one datasource, mapped to a human description for Keycloak."""
    return {
        column_clearance_role(datasource_name, COLUMN_LEVEL_CONFIDENTIAL): (
            f"See the real values of confidential and PII columns in datasource "
            f"'{datasource_name}' (otherwise masked)"
        ),
        column_clearance_role(datasource_name, COLUMN_LEVEL_RESTRICTED): (
            f"Use and see restricted columns in datasource '{datasource_name}' "
            f"(otherwise hidden and refused)"
        ),
    }


class Clearance:
    """Immutable pair of data-clearance grants held by one caller."""

    __slots__ = ("confidential", "restricted")

    def __init__(self, confidential: bool = False, restricted: bool = False) -> None:
        self.confidential = bool(confidential)
        self.restricted = bool(restricted)

    @classmethod
    def none(cls) -> "Clearance":
        """No clearance. The default everywhere, so a forgotten argument fails safe."""
        return cls(False, False)

    @classmethod
    def full(cls) -> "Clearance":
        """Both levels unlocked — insightx-admin, like the table-role bypass."""
        return cls(True, True)

    @classmethod
    def from_state(cls, state: Optional[dict[str, Any]]) -> "Clearance":
        """
        Rebuild from the plain dict carried on NLQueryState.

        The graph state is a TypedDict that LangGraph checkpoints, so every
        value in it has to survive a JSON round-trip — hence a dict of bools on
        the state and this object only at the edges. Same reason
        `allowed_tables` is a list there rather than a set.
        """
        raw = (state or {}).get("clearance") or {}
        return cls(bool(raw.get("confidential")), bool(raw.get("restricted")))

    def as_dict(self) -> dict[str, bool]:
        return {"confidential": self.confidential, "restricted": self.restricted}

    def __bool__(self) -> bool:
        return self.confidential or self.restricted

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Clearance):
            return NotImplemented
        return (self.confidential, self.restricted) == (other.confidential, other.restricted)

    def __hash__(self) -> int:
        return hash((self.confidential, self.restricted))

    def __repr__(self) -> str:
        return f"Clearance(confidential={self.confidential}, restricted={self.restricted})"
