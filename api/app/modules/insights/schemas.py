"""
app/modules/insights/schemas.py

M4 — Create Insight, extended by M5 (History & Versioning) and M6 (Export,
Share & Embed).

An insight is a whole-conversation PDF REPORT. Versioning applies to reports:
saving from chat can either create a new report (v1) or bump an existing
report to a new version (v2, v3, …) by regenerating its PDF from the
now-longer conversation. See `app/db/models/insight.py` for the full write-up.

TIMESTAMP AND ID TYPING: every id and timestamp on the wire is a `str`, not a
UUID/datetime. That is this codebase's convention, not an oversight — services
return plain dicts with UUIDs str()-ed and datetimes .isoformat()-ed, and
routers do `SomeResponse(**result)`. Nothing here uses
`ConfigDict(from_attributes=True)`; see app/modules/glossary/service.py's
_to_response_dict() for the canonical example.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# M6 share visibility.
ShareVisibility = Literal["public", "private"]


# ─────────────────────────────────────────────────────────────────────────
# M4 — create / read
# ─────────────────────────────────────────────────────────────────────────

class InsightGenerateRequest(BaseModel):
    """
    POST /api/v1/insights/ — creates a NEW report (version 1).

    For adding a version to an EXISTING report, use
    POST /api/v1/insights/{id}/versions with NewVersionRequest below — different
    URL rather than an overloaded body, because the two are meaningfully
    different actions (title choice, notifications, audit action name).
    """
    title:            str = Field(..., min_length=1, max_length=255)
    conversation_id:  str = Field(..., min_length=1)


class NewVersionRequest(BaseModel):
    """
    POST /api/v1/insights/{id}/versions — appends a new version to an existing
    report by regenerating its PDF from the current state of the conversation.

    The title comes from the parent insight (that's the whole point of "update
    the same file"), so this body carries only the source conversation. It can
    be a different conversation than the previous version if the user genuinely
    wants that, though the normal case is "same conversation, more turns".
    """
    conversation_id: str = Field(..., min_length=1)


class InsightRenameRequest(BaseModel):
    """PATCH /api/v1/insights/{id} — currently only supports renaming."""
    title: str = Field(..., min_length=1, max_length=255)


class InsightSummary(BaseModel):
    """List-item shape for GET /api/v1/insights/ — deliberately lightweight."""
    id:               str
    title:            str
    # Optional: a report outlives its source datasource being deleted
    # (ON DELETE SET NULL — see 0010_add_datasource_foreign_keys.py).
    datasource_id:    Optional[str] = None
    datasource_name:  Optional[str] = None
    conversation_id:  Optional[str] = None
    current_version:  int
    created_at:       str


class InsightListResponse(BaseModel):
    items:  list[InsightSummary]
    total:  int
    limit:  int
    offset: int


class InsightDetail(BaseModel):
    """Full shape for GET /api/v1/insights/{id} — everything the viewer needs."""
    id:                str
    title:             str
    # Optional: a report outlives its source datasource being deleted
    # (ON DELETE SET NULL — see 0010_add_datasource_foreign_keys.py).
    datasource_id:     Optional[str] = None
    datasource_name:   Optional[str] = None
    conversation_id:   Optional[str] = None
    current_version:   int
    # These three describe the CURRENT HEAD VERSION's PDF only. Per-version
    # PDFs are fetched via GET /insights/{id}/versions/{n}/download.
    pdf_filename:      str
    pdf_size_bytes:    int
    pdf_download_url:  str
    created_at:        str
    updated_at:        str


class InsightDownloadResponse(BaseModel):
    """Response for GET /api/v1/insights/{id}/download — mirrors ArtifactDownloadResponse."""
    download_url:        str
    expires_in_seconds:  int


# ─────────────────────────────────────────────────────────────────────────
# M5 — versions & audit (Stories 115255 / 115256 / 115257)
# ─────────────────────────────────────────────────────────────────────────

class InsightVersionSummary(BaseModel):
    """
    One timeline entry.

    Carries the full per-version PDF pointer + `synthesis` + `turn_count` so
    the History tab can (a) offer a per-version download button and
    (b) render the compare view entirely from the list response, with no extra
    round trip per selected version.
    """
    id:              str
    insight_id:      str
    version_number:  int
    title:           str
    pdf_filename:    str
    pdf_size_bytes:  int
    # A fresh pre-signed URL for THIS version's PDF, computed at list time so
    # the timeline can show a per-version Download button without a follow-up
    # fetch per row.
    pdf_download_url: str
    # Plain text — line-diffed by the compare view.
    synthesis:       Optional[str] = None
    turn_count:      int
    created_by:      str
    created_by_name: Optional[str] = None
    change_summary:  Optional[str] = None
    created_at:      str


class InsightVersionListResponse(BaseModel):
    items:  list[InsightVersionSummary]
    total:  int
    limit:  int
    offset: int


class InsightAuditEntry(BaseModel):
    id:                str
    insight_id:        str
    action:            str
    restored_version:  Optional[int] = None
    details:           Optional[Any] = None
    performed_by:      str
    performed_by_name: Optional[str] = None
    created_at:        str


class InsightAuditListResponse(BaseModel):
    items:  list[InsightAuditEntry]
    total:  int
    limit:  int
    offset: int


# ─────────────────────────────────────────────────────────────────────────
# M6 — share & embed (Stories 115259 / 115260)
# ─────────────────────────────────────────────────────────────────────────

class ShareCreateRequest(BaseModel):
    """POST /api/v1/insights/{id}/share."""
    visibility: ShareVisibility = "private"

    # Only meaningful for visibility='private'. Normalised to lowercase and
    # de-duplicated by the validator so the membership test at resolve time is
    # a plain `in` against already-canonical values.
    allowed_emails: Optional[list[str]] = None

    # ISO-8601 string. Parsed and validated in share_service rather than here,
    # so the "expiry must be in the future" error surfaces as the same
    # ValueError→400 the rest of the service layer raises.
    expires_at: Optional[str] = None

    watermark: bool = True

    # NO refresh_interval_seconds — see app/db/models/insight_share.py for why
    # a report embed does not poll.

    @field_validator("allowed_emails")
    @classmethod
    def _normalise_emails(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if v is None:
            return None
        seen: list[str] = []
        for raw in v:
            email = (raw or "").strip().lower()
            if email and email not in seen:
                seen.append(email)
        return seen

    @model_validator(mode="after")
    def _private_needs_recipients(self) -> "ShareCreateRequest":
        if self.visibility == "private" and not self.allowed_emails:
            raise ValueError(
                "A private share needs at least one recipient email. "
                "Use visibility='public' for a link anyone can open."
            )
        return self


class ShareResponse(BaseModel):
    """
    One share record. `share_url` and `embed_url` are assembled server-side
    from settings.frontend_url so the frontend never has to know how to build
    them — and so a deployment behind a different public hostname produces
    correct links without a frontend rebuild.
    """
    id:                       str
    insight_id:               str
    share_token:              str
    visibility:               ShareVisibility
    allowed_emails:           Optional[list[str]] = None
    watermark:                bool
    expires_at:               Optional[str] = None
    revoked_at:               Optional[str] = None
    is_active:                bool
    share_url:                str
    embed_url:                str
    created_by:               str
    created_at:               str


class ShareListResponse(BaseModel):
    items: list[ShareResponse]
    total: int


# ─────────────────────────────────────────────────────────────────────────
# M6 — the PUBLIC (unauthenticated) view shape
# ─────────────────────────────────────────────────────────────────────────

class PublicInsightView(BaseModel):
    """
    GET /api/v1/public/insights/{token} — what an anonymous viewer sees.

    Deliberately NARROW. Notably absent: `datasource_id`, `datasource_name`,
    `conversation_id`, `tenant_id`, `user_id`, `current_version`. A share link
    grants "look at this report", not "learn what workspace it came from or
    what else exists in that workspace".

    `pdf_download_url` is a fresh pre-signed URL for the CURRENT head PDF,
    minted per request — a new version saved by the owner is picked up the
    next time the shared page loads (or the embed's host page reloads).
    """
    title:            str
    watermark:        bool
    pdf_download_url: str
    created_at:       str
