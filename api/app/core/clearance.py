"""
api/app/core/clearance.py

Data clearance — what a caller is permitted to SEE, as opposed to what they are
permitted to reach.

WHY THIS IS A SEPARATE CONCEPT FROM EVERY OTHER GUARD IN THIS APP
─────────────────────────────────────────────────────────────────
`guards.py` answers "may this caller use this datasource / this table". That is
resource access, and `insightx-admin` bypasses all of it, which is correct:
an administrator manages the platform.

Clearance answers a different question — "may this caller read the VALUES in a
column classified as sensitive". Administering a platform is not the same as
being cleared to read customer national ID numbers, and in a banking deployment
an audit will care about the difference. So the two clearance roles here are
deliberately NOT granted by `insightx-admin`, and `get_data_clearance()` in
guards.py deliberately does not route through the helpers that carry that
bypass.

It lives in `app/core/` rather than under `modules/nl_query/` because
`guards.py` produces it and the NL-query pipeline only consumes it; the other
direction would be a layering inversion.

THE TWO GRANTS ARE ORTHOGONAL, and the combination is worth stating because it
surprises people:

  data:confidential:read   values of `confidential` and `pii_flag` columns are
                           returned in the clear instead of masked.
  data:restricted:read     `restricted` columns become visible to the model and
                           nameable in SQL at all.

Holding `restricted` WITHOUT `confidential` is a real and coherent state: the
column becomes queryable, but its values still come back masked. That is
"you may use this column to filter and group, but not to read", which is
exactly what an analyst working over sensitive data usually needs.

Absent identity means NO clearance. An external API key carries no Keycloak
roles at all, so it gets the strictest treatment — the opposite default from
`allowed_tables`, where `None` means unrestricted. The asymmetry is
deliberate: a missing identity should never widen what is visible.
"""
from __future__ import annotations

from typing import Any, Optional

# Keycloak client roles. Not schema-derived, so keycloak_roles.py cannot
# introspect them into existence the way it does feat:{ds}:read — they are
# created by hand, like feat:annotation:generate.
DATA_CONFIDENTIAL_ROLE = "data:confidential:read"
DATA_RESTRICTED_ROLE = "data:restricted:read"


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
