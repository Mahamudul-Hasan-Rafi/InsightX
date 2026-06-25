# api/app/modules/annotations/router.py
#
# HTTP layer only — no business logic.
# Route order: /relationships paths MUST appear before /{table_name} paths
# to prevent FastAPI matching the literal string "relationships" as a table_name.

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.modules.annotations import service
from app.modules.annotations.schemas import (
    RelationshipCreatePayload,
    RelationshipListResponse,
    RelationshipResponse,
    TableAnnotationPutPayload,
    TableAnnotationResponse,
)


async def get_current_user() -> dict:
    """Placeholder auth dependency — returns a hardcoded dev user."""
    return {
        "id":        "dev-user-001",
        "tenant_id": "dev-tenant-001",
    }


CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


# ── Relationships (must be declared before /{table_name} routes) ─────────────

@router.get(
    "/{datasource_id}/{schema_name}/relationships",
    response_model=RelationshipListResponse,
    summary="List all relationships for a schema",
)
async def list_relationships(
    datasource_id: str,
    schema_name:   str,
    current_user:  CurrentUser,
    db:            DB,
) -> RelationshipListResponse:
    try:
        result = await service.get_schema_relationships(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return RelationshipListResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to list relationships: {exc}",
        )


@router.post(
    "/{datasource_id}/{schema_name}/relationships",
    response_model=RelationshipResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a relationship",
)
async def create_relationship(
    datasource_id: str,
    schema_name:   str,
    payload:       RelationshipCreatePayload,
    current_user:  CurrentUser,
    db:            DB,
) -> RelationshipResponse:
    try:
        result = await service.create_relationship(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            tenant_id     = current_user["tenant_id"],
            payload       = payload,
            db            = db,
        )
        return RelationshipResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to create relationship: {exc}",
        )


@router.delete(
    "/{datasource_id}/{schema_name}/relationships/{relationship_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a relationship",
)
async def delete_relationship(
    datasource_id:   str,
    schema_name:     str,
    relationship_id: str,
    current_user:    CurrentUser,
    db:              DB,
) -> None:
    try:
        await service.delete_relationship(
            datasource_id   = datasource_id,
            schema_name     = schema_name,
            relationship_id = relationship_id,
            tenant_id       = current_user["tenant_id"],
            db              = db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to delete relationship: {exc}",
        )


# ── Table annotations (after /relationships routes) ───────────────────────────

@router.get(
    "/{datasource_id}/{schema_name}/{table_name}",
    response_model=TableAnnotationResponse,
    summary="Get annotations for a table",
)
async def get_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    current_user:  CurrentUser,
    db:            DB,
) -> TableAnnotationResponse:
    try:
        result = await service.get_table_annotations(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            table_name    = table_name,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return TableAnnotationResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch annotations: {exc}",
        )


@router.put(
    "/{datasource_id}/{schema_name}/{table_name}",
    response_model=TableAnnotationResponse,
    summary="Save annotations for a table",
)
async def put_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    payload:       TableAnnotationPutPayload,
    current_user:  CurrentUser,
    db:            DB,
) -> TableAnnotationResponse:
    try:
        result = await service.put_table_annotations(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            table_name    = table_name,
            tenant_id     = current_user["tenant_id"],
            payload       = payload,
            db            = db,
        )
        return TableAnnotationResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to save annotations: {exc}",
        )
