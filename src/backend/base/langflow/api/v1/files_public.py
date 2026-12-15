"""Attachments from a shareable-playground visitor who does not own the flow.

The flow upload route requires the flow's owner, so a visitor on a deployment that requires
login could not attach a file. This route takes an attachment for a flow anyone may run, under
the same direct-link grant as the public run, and stores it in the flow's own storage, where the
public run's path gate already looks. Anyone with the link can call it, so it is throttled per
client, takes only the chat attachment types, and has its own smaller size limit.
"""

from __future__ import annotations

from http import HTTPStatus
from pathlib import PurePath
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from lfx.base.data.utils import IMG_FILE_TYPES, TEXT_FILE_TYPES
from lfx.services.settings.service import SettingsService

from langflow.api.utils.core import _get_validated_path_segment
from langflow.api.v1.files import _form_upload_file, _parse_upload_form, _store_flow_upload
from langflow.api.v1.schemas import UploadFileResponse
from langflow.services.authorization.public_access import (
    PUBLIC_FLOW_NOT_FOUND_DETAIL,
    PublicResourceAction,
    authorize_public_flow_access,
    public_execution_user,
)
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_settings_service, get_storage_service, session_scope
from langflow.services.rate_limit import check_rate_limit

router = APIRouter(tags=["Files"], prefix="/files/public", include_in_schema=False)

# The types the Chat Input accepts; nothing else can reach a run from the playground's attach button.
PUBLIC_ATTACHMENT_EXTENSIONS = frozenset(TEXT_FILE_TYPES + IMG_FILE_TYPES)
UNSUPPORTED_ATTACHMENT_DETAIL = "This file type can't be attached."
# The stored name is "<19-character UTC time>_<32 hex>_<name>", and storage holds a name of at most 255 bytes.
MAX_ATTACHMENT_NAME_BYTES = 255 - (19 + 1) - (32 + 1)


def _check_attachment_name(file_name: str | None) -> None:
    if not file_name:
        raise HTTPException(status_code=HTTPStatus.UNSUPPORTED_MEDIA_TYPE, detail=UNSUPPORTED_ATTACHMENT_DETAIL)
    _get_validated_path_segment(file_name, label="file name")
    if len(file_name.encode("utf-8")) > MAX_ATTACHMENT_NAME_BYTES:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail=f"File name is too long. Maximum {MAX_ATTACHMENT_NAME_BYTES} bytes allowed.",
        )
    if PurePath(file_name).suffix.lower().removeprefix(".") not in PUBLIC_ATTACHMENT_EXTENSIONS:
        raise HTTPException(status_code=HTTPStatus.UNSUPPORTED_MEDIA_TYPE, detail=UNSUPPORTED_ATTACHMENT_DETAIL)


async def _authorize_upload(flow_id: UUID, request: Request) -> None:
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        if flow is None:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=PUBLIC_FLOW_NOT_FOUND_DETAIL)
        # A visitor may attach only where they may run: the same grant, so private flows stay a 404.
        await authorize_public_flow_access(
            flow=flow,
            action=PublicResourceAction.EXECUTE,
            request_host=request.url.hostname,
            session=session,
        )


@router.post("/upload/{flow_id}", status_code=HTTPStatus.CREATED)
async def upload_public_flow_file(
    flow_id: UUID,
    request: Request,
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
) -> UploadFileResponse:
    """Store a visitor's chat attachment for a public flow and return the path the run accepts."""
    settings = settings_service.settings
    # Throttled before any lookup or service, so a flood costs no database or storage work.
    if settings.rate_limit_enabled:
        check_rate_limit(request, scope="public-upload", limit_per_minute=settings.public_flow_rate_limit_per_minute)
    await _authorize_upload(flow_id, request)

    max_size_mb = settings.public_upload_limit_mb
    form = await _parse_upload_form(request, max_size_mb=max_size_mb)
    try:
        file = _form_upload_file(form)
        _check_attachment_name(file.filename)
        return await _store_flow_upload(
            file, flow_id, public_execution_user(), get_storage_service(), max_size_mb, unguessable_name=True
        )
    finally:
        await form.close()
