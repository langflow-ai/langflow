"""Contract tests for the five wave-1 Google Workspace actions.

Each action is driven end to end — component inputs in, Google request out,
recorded response in, Langflow ``Data`` out — with no network and no
credentials. What is pinned here is the part a Google SDK upgrade or a component
refactor could silently change: the request Google actually receives, the shape
of the returned data, and the mapping from provider failures onto the sanitized
error vocabulary.
"""

from __future__ import annotations

import base64
import email
import json
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import lfx_google.components.google as google_bundle
import pytest
from lfx.custom.custom_component.component import Component
from lfx.integrations import (
    AuthExpiredError,
    ConnectionNotAuthorizedError,
    InvalidRequestError,
    ProviderUnavailableError,
    RateLimitedError,
    ResourceNotFoundError,
    ScopeMissingError,
)
from lfx.schema.properties import Source
from lfx.utils.file_path_security import LocalFileAccessError
from lfx_google.components.google import (
    GmailSendComponent,
    GoogleCalendarCreateComponent,
    GoogleCalendarListComponent,
    GoogleDriveFetchComponent,
    GoogleDriveListComponent,
)

from conftest import (
    FAKE_ACCESS_TOKEN,
    FAKE_REFRESHED_TOKEN,
    FLOW_ID,
    json_response,
    load_fixture,
    media_response,
    wire,
)

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
CALENDAR_WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"


def test_no_input_shadows_a_component_attribute() -> None:
    """No bundle input may be named after an attribute of the Component base class.

    ``set_attributes`` stores input values in ``_attributes`` and they are read back
    through ``Component.__getattr__`` — which Python only consults when ordinary
    attribute lookup fails. An input named after a class attribute (``description``)
    or a method (``start``) therefore resolves to the base-class value and the user's
    value is silently dropped; ``set_attributes``' reserved-word guard does not catch
    it, because it only looks at ``self.__dict__``. This covers every component the
    bundle exports, not only the wave-1 actions.
    """
    reserved = set(dir(Component))
    shadowed = {
        f"{name}.{field.name}"
        for name in google_bundle.__all__
        for field in getattr(getattr(google_bundle, name), "inputs", [])
        if field.name in reserved
    }
    assert shadowed == set()


def test_no_output_method_shadows_a_component_attribute() -> None:
    """No bundle output method may be named after an attribute of the Component base class.

    An output method is an ordinary method on the subclass, so it replaces the
    base-class attribute of the same name for every caller, the framework
    included. Gmail Send once named its output method ``send_message``:
    ``send_error`` then called it with the error message, and the run failed with
    a TypeError that hid the provider error it was reporting.
    """
    reserved = set(dir(Component))
    shadowed = {
        f"{name}.{output.method}"
        for name in google_bundle.__all__
        for output in getattr(getattr(google_bundle, name), "outputs", [])
        if output.method in reserved
    }
    assert shadowed == set()


async def test_gmail_send_failure_reaches_the_framework_error_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed send surfaces its own error rather than a TypeError from the error path."""
    sent = []

    async def record(self, message, id_=None, *, skip_db_update=False):  # noqa: ARG001
        sent.append(message)
        return message

    monkeypatch.setattr(Component, "send_message", record)
    component = gmail_send_component()
    wire(component, [])
    error = ScopeMissingError(frozenset({GMAIL_SEND_SCOPE}), provider="google")

    await component.send_error(
        exception=error,
        session_id="session-1",
        trace_name="Gmail",
        source=Source(id="gmail-send", display_name="Gmail", source="Gmail"),
    )

    assert len(sent) == 1
    assert "does not grant every scope" in sent[0].text


def query_of(uri: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(uri).query)


@contextmanager
def restricted_file_access(config_dir):
    """Turn on LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS containment for the duration.

    Same shape as ``src/bundles/ibm/tests/test_db2_security.py::_restricted_file_access``.
    """
    with patch("lfx.utils.file_path_security.get_settings_service") as mock_get:
        settings = MagicMock()
        settings.settings.restrict_local_file_access = True
        settings.settings.config_dir = str(config_dir)
        settings.settings.database_url = ""
        mock_get.return_value = settings
        yield


@pytest.fixture
def flow_storage_dir(tmp_path):
    """Keep attachment contract tests inside the executing flow's storage scope."""
    config_dir = tmp_path / "storage"
    scope_dir = config_dir / FLOW_ID
    scope_dir.mkdir(parents=True)
    with restricted_file_access(config_dir):
        yield scope_dir


def _authorization(recorded_request) -> str:
    """Return the Authorization header of one recorded httplib2 request."""
    headers = recorded_request[3] or {}
    for key, value in headers.items():
        if key.lower() == "authorization":
            return value
    return ""


def gmail_send_component(**overrides):
    defaults = {
        "to": ["recipient@example.com"],
        "cc": [],
        "bcc": [],
        "subject": "Quarterly report",
        "body": "Attached below.",
        "body_is_html": False,
        "attachments": [],
        "thread_id": "",
    }
    defaults.update(overrides)
    return GmailSendComponent(**defaults)


def drive_list_component(**overrides):
    defaults = {
        "query": "",
        "page_size": 100,
        "page_token": "",
        "order_by": "",
        "include_shared_drives": False,
        "fields": "",
    }
    defaults.update(overrides)
    return GoogleDriveListComponent(**defaults)


def drive_fetch_component(**overrides):
    defaults = {
        "file_id": "drive-file-quarterly-report",
        "export_mime_type": "",
        "acknowledge_abuse": False,
        "supports_all_drives": False,
    }
    defaults.update(overrides)
    return GoogleDriveFetchComponent(**defaults)


def calendar_list_component(**overrides):
    defaults = {
        "calendar_id": "primary",
        "time_min": "",
        "time_max": "",
        "query": "",
        "max_results": 250,
        "single_events": True,
        "order_by": "startTime",
        "page_token": "",
    }
    defaults.update(overrides)
    return GoogleCalendarListComponent(**defaults)


def calendar_create_component(**overrides):
    defaults = {
        "calendar_id": "primary",
        "summary": "Langflow sync",
        "start_time": "2026-09-10T14:00:00Z",
        "end_time": "2026-09-10T15:00:00Z",
        "event_description": "",
        "location": "",
        "attendees": [],
        "send_updates": "none",
        "recurrence": [],
        "conference_data_version": 0,
    }
    defaults.update(overrides)
    return GoogleCalendarCreateComponent(**defaults)


# --------------------------------------------------------------------------
# Gmail: Send Email
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_posts_a_base64url_rfc2822_message() -> None:
    component = gmail_send_component(
        to=["one@example.com", "two@example.com"],
        cc=["cc@example.com"],
        subject="Quarterly report",
        body="Numbers attached.",
        thread_id="thread-0001",
        in_reply_to="<original@example.com>",
    )
    http = wire(component, [json_response("gmail_send_response")])

    result = await component.send_email()

    uri, method, body, _headers = http.request_sequence[0]
    assert method == "POST"
    assert uri.startswith("https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
    payload = json.loads(body)
    assert payload["threadId"] == "thread-0001"
    message = email.message_from_bytes(base64.urlsafe_b64decode(payload["raw"]))
    assert message["To"] == "one@example.com, two@example.com"
    assert message["Cc"] == "cc@example.com"
    assert message["Subject"] == "Quarterly report"
    assert message["In-Reply-To"] == "<original@example.com>"
    assert message["References"] == "<original@example.com>"
    assert result.data == load_fixture("gmail_send_response")


@pytest.mark.usefixtures("resolver")
async def test_gmail_thread_requires_the_original_message_id_before_sending() -> None:
    component = gmail_send_component(thread_id="thread-0001")
    http = wire(component, [])
    with pytest.raises(ValueError, match="In Reply To"):
        await component.send_email()
    assert http.request_sequence == []


@pytest.mark.usefixtures("resolver")
async def test_gmail_attachment_reply_preserves_reference_headers(flow_storage_dir) -> None:
    attachment = flow_storage_dir / "report.txt"
    attachment.write_text("Report", encoding="utf-8")
    component = gmail_send_component(
        thread_id="thread-0001",
        in_reply_to="<parent@example.com>",
        references="<original@example.com> <parent@example.com>",
        attachments=[str(attachment)],
    )
    http = wire(component, [json_response("gmail_send_response")])
    await component.send_email()
    payload = http.request_sequence[0][2]
    if isinstance(payload, str):
        payload = payload.encode()
    assert b'"threadId": "thread-0001"' in payload
    assert b"In-Reply-To: <parent@example.com>" in payload
    assert b"References: <original@example.com> <parent@example.com>" in payload


async def test_gmail_send_requests_only_the_send_scope(resolver) -> None:
    component = gmail_send_component()
    wire(component, [json_response("gmail_send_response")])

    await component.send_email()

    assert resolver.requests[0].required_scopes == frozenset({GMAIL_SEND_SCOPE})
    assert resolver.requests[0].ref.to_handle() == "google/work"


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_html_body_is_multipart_alternative() -> None:
    component = gmail_send_component(body="<p>Hi</p>", body_is_html=True)
    http = wire(component, [json_response("gmail_send_response")])

    await component.send_email()

    payload = json.loads(http.request_sequence[0][2])
    message = email.message_from_bytes(base64.urlsafe_b64decode(payload["raw"]))
    assert message.is_multipart()
    subtypes = {part.get_content_subtype() for part in message.walk() if not part.is_multipart()}
    assert "html" in subtypes


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_with_attachments_uses_the_upload_endpoint(flow_storage_dir) -> None:
    attachment = flow_storage_dir / "report.txt"
    attachment.write_text("quarterly numbers", encoding="utf-8")
    component = gmail_send_component(attachments=[str(attachment)])
    http = wire(component, [json_response("gmail_send_response")])

    await component.send_email()

    uri, method, body, _headers = http.request_sequence[0]
    assert method == "POST"
    assert "/upload/" in uri
    assert query_of(uri)["uploadType"] == ["multipart"]
    # The bytes on the wire really came from that file, under that filename.
    wire_bytes = body if isinstance(body, bytes) else body.encode()
    assert b"report.txt" in wire_bytes
    assert base64.b64encode(b"quarterly numbers") in wire_bytes


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_attachment_outside_the_storage_scope_is_denied(tmp_path) -> None:
    """Attachment bytes leave the deployment by email, so containment is enforced.

    Under LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS an attachment path outside the executing
    flow's storage scope must be refused before it is read, or a flow editor could mail
    themselves any file the server can read.
    """
    config_dir = tmp_path / "config"
    (config_dir / FLOW_ID).mkdir(parents=True)
    outside = tmp_path / "etc-passwd"
    outside.write_text("root:x:0:0:", encoding="utf-8")
    component = gmail_send_component(attachments=[str(outside)])
    wire(component, [json_response("gmail_send_response")])

    with restricted_file_access(config_dir), pytest.raises(LocalFileAccessError):
        await component.send_email()


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_attaches_a_file_inside_the_storage_scope(tmp_path) -> None:
    """Containment is a boundary, not a ban: an in-scope upload still attaches."""
    config_dir = tmp_path / "config"
    scope_dir = config_dir / FLOW_ID
    scope_dir.mkdir(parents=True)
    attachment = scope_dir / "report.txt"
    attachment.write_text("quarterly numbers", encoding="utf-8")
    component = gmail_send_component(attachments=[str(attachment)])
    http = wire(component, [json_response("gmail_send_response")])

    with restricted_file_access(config_dir):
        await component.send_email()

    wire_bytes = http.request_sequence[0][2]
    wire_bytes = wire_bytes if isinstance(wire_bytes, bytes) else wire_bytes.encode()
    assert base64.b64encode(b"quarterly numbers") in wire_bytes


@pytest.mark.usefixtures("resolver")
async def test_gmail_send_rejects_an_empty_recipient_list() -> None:
    component = gmail_send_component(to=[])
    wire(component, [json_response("gmail_send_response")])

    with pytest.raises(ValueError, match="At least one recipient"):
        await component.send_email()


# --------------------------------------------------------------------------
# Drive: List Files
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_drive_list_sends_the_declared_query_parameters() -> None:
    component = drive_list_component(
        query="name contains 'report'",
        page_size=25,
        page_token="PAGE-2",  # noqa: S106 - a Drive paging cursor, not a credential
        order_by="modifiedTime desc",
        include_shared_drives=True,
    )
    http = wire(component, [json_response("drive_list_response")])

    await component.list_page()

    uri, method, _body, _headers = http.request_sequence[0]
    assert method == "GET"
    params = query_of(uri)
    assert params["q"] == ["name contains 'report'"]
    assert params["pageSize"] == ["25"]
    assert params["pageToken"] == ["PAGE-2"]
    assert params["orderBy"] == ["modifiedTime desc"]
    assert params["includeItemsFromAllDrives"] == ["true"]
    assert params["supportsAllDrives"] == ["true"]


@pytest.mark.usefixtures("resolver")
async def test_drive_list_omits_shared_drive_flags_by_default() -> None:
    component = drive_list_component()
    http = wire(component, [json_response("drive_list_response")])

    await component.list_page()

    params = query_of(http.request_sequence[0][0])
    assert "includeItemsFromAllDrives" not in params
    assert "supportsAllDrives" not in params


@pytest.mark.usefixtures("resolver")
async def test_drive_list_returns_files_and_paging_metadata() -> None:
    component = drive_list_component()
    wire(component, [json_response("drive_list_response")])
    expected = load_fixture("drive_list_response")

    result = await component.list_page()

    assert result.data["files"] == expected["files"]
    assert result.data["next_page_token"] == expected["nextPageToken"]
    assert result.data["incomplete_search"] is False


@pytest.mark.usefixtures("resolver")
async def test_drive_list_dataframe_has_one_row_per_file() -> None:
    component = drive_list_component()
    wire(component, [json_response("drive_list_response")])

    frame = await component.list_files()

    assert len(frame) == len(load_fixture("drive_list_response")["files"])
    assert list(frame["id"]) == [entry["id"] for entry in load_fixture("drive_list_response")["files"]]


@pytest.mark.usefixtures("resolver")
async def test_drive_list_spends_one_call_for_both_outputs() -> None:
    component = drive_list_component()
    http = wire(component, [json_response("drive_list_response")])

    await component.list_page()
    await component.list_files()

    assert len(http.request_sequence) == 1


@pytest.mark.usefixtures("resolver")
async def test_drive_list_rejects_an_out_of_range_page_size() -> None:
    component = drive_list_component(page_size=5000)
    wire(component, [json_response("drive_list_response")])

    with pytest.raises(ValueError, match="page_size must be between"):
        await component.list_page()


# --------------------------------------------------------------------------
# Drive: Fetch File
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_downloads_media_for_a_binary_file() -> None:
    component = drive_fetch_component()
    wire(
        component,
        [json_response("drive_fetch_metadata"), media_response(b"line one\nline two\n")],
    )

    result = await component.fetch_file()

    assert result.data["id"] == load_fixture("drive_fetch_metadata")["id"]
    assert result.data["content"] == "line one\nline two\n"
    assert result.data["content_encoding"] == "utf-8"
    assert result.data["content_mime_type"] == "text/plain"
    assert result.data["exported"] is False


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_base64_encodes_non_text_content() -> None:
    metadata = dict(load_fixture("drive_fetch_metadata"), mimeType="application/pdf")
    payload = b"%PDF-1.7\x00\x01\x02"
    wire_responses = [
        ({"status": "200", "content-type": "application/json"}, json.dumps(metadata).encode()),
        media_response(payload),
    ]
    component = drive_fetch_component()
    wire(component, wire_responses)

    result = await component.fetch_file()

    assert result.data["content_encoding"] == "base64"
    assert base64.b64decode(result.data["content"]) == payload


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_exports_google_native_documents() -> None:
    component = drive_fetch_component(
        file_id="drive-doc-meeting-notes",
        export_mime_type="text/plain",
    )
    http = wire(
        component,
        [json_response("drive_fetch_doc_metadata"), media_response(b"Meeting notes body")],
    )

    result = await component.fetch_file()

    export_uri = http.request_sequence[1][0]
    assert "/export" in export_uri
    assert query_of(export_uri)["mimeType"] == ["text/plain"]
    assert result.data["exported"] is True
    assert result.data["content"] == "Meeting notes body"
    assert result.data["content_mime_type"] == "text/plain"


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_passes_acknowledge_abuse_only_on_media_downloads() -> None:
    component = drive_fetch_component(acknowledge_abuse=True)
    http = wire(component, [json_response("drive_fetch_metadata"), media_response(b"bytes")])

    await component.fetch_file()

    assert query_of(http.request_sequence[1][0])["acknowledgeAbuse"] == ["true"]


# --------------------------------------------------------------------------
# Calendar: List Events
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_calendar_list_sends_expansion_and_ordering() -> None:
    component = calendar_list_component(
        time_min="2026-09-01T00:00:00Z",
        time_max="2026-09-30T00:00:00Z",
        query="review",
        max_results=50,
    )
    http = wire(component, [json_response("calendar_list_response")])

    await component.list_page()

    uri = http.request_sequence[0][0]
    assert uri.startswith("https://www.googleapis.com/calendar/v3/calendars/primary/events")
    params = query_of(uri)
    assert params["singleEvents"] == ["true"]
    assert params["orderBy"] == ["startTime"]
    assert params["timeMin"] == ["2026-09-01T00:00:00Z"]
    assert params["timeMax"] == ["2026-09-30T00:00:00Z"]
    assert params["q"] == ["review"]
    assert params["maxResults"] == ["50"]


@pytest.mark.usefixtures("resolver")
async def test_calendar_list_returns_events_and_sync_tokens() -> None:
    component = calendar_list_component()
    wire(component, [json_response("calendar_list_response")])
    expected = load_fixture("calendar_list_response")

    result = await component.list_page()

    assert result.data["events"] == expected["items"]
    assert result.data["next_page_token"] == expected["nextPageToken"]
    assert result.data["next_sync_token"] == expected["nextSyncToken"]
    assert result.data["time_zone"] == expected["timeZone"]


@pytest.mark.usefixtures("resolver")
async def test_calendar_list_rejects_start_time_ordering_without_expansion() -> None:
    component = calendar_list_component(single_events=False, order_by="startTime")
    wire(component, [json_response("calendar_list_response")])

    with pytest.raises(ValueError, match="Expand Recurring Events"):
        await component.list_page()


async def test_calendar_list_requests_only_the_readonly_scope(resolver) -> None:
    component = calendar_list_component()
    wire(component, [json_response("calendar_list_response")])

    await component.list_page()

    assert resolver.requests[0].required_scopes == frozenset({CALENDAR_READONLY_SCOPE})


# --------------------------------------------------------------------------
# Calendar: Create Event
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_calendar_create_posts_the_event_body() -> None:
    component = calendar_create_component(
        event_description="Weekly",
        location="Remote",
        attendees=["teammate@example.com"],
        send_updates="all",
        recurrence=["RRULE:FREQ=WEEKLY;COUNT=4"],
        time_zone="Etc/UTC",
        conference_data_version=1,
    )
    http = wire(component, [json_response("calendar_create_response")])

    result = await component.create_event()

    uri, method, body, _headers = http.request_sequence[0]
    assert method == "POST"
    params = query_of(uri)
    assert params["sendUpdates"] == ["all"]
    assert params["conferenceDataVersion"] == ["1"]
    payload = json.loads(body)
    # Every optional body field the component claims to send is asserted here: an
    # input shadowed by a base-class attribute (the `description` bug) is invisible
    # unless the value the user supplied is read back off the wire.
    assert payload == {
        "summary": "Langflow sync",
        "start": {"dateTime": "2026-09-10T14:00:00Z", "timeZone": "Etc/UTC"},
        "end": {"dateTime": "2026-09-10T15:00:00Z", "timeZone": "Etc/UTC"},
        "description": "Weekly",
        "location": "Remote",
        "attendees": [{"email": "teammate@example.com"}],
        "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=4"],
    }
    assert result.data == load_fixture("calendar_create_response")


@pytest.mark.usefixtures("resolver")
async def test_calendar_create_omits_the_optional_fields_it_was_not_given() -> None:
    component = calendar_create_component()
    http = wire(component, [json_response("calendar_create_response")])

    await component.create_event()

    payload = json.loads(http.request_sequence[0][2])
    assert set(payload) == {"summary", "start", "end"}


@pytest.mark.usefixtures("resolver")
async def test_calendar_create_treats_a_bare_date_as_an_all_day_event() -> None:
    component = calendar_create_component(start_time="2026-09-10", end_time="2026-09-11")
    http = wire(component, [json_response("calendar_create_response")])

    await component.create_event()

    payload = json.loads(http.request_sequence[0][2])
    assert payload["start"] == {"date": "2026-09-10"}
    assert payload["end"] == {"date": "2026-09-11"}


async def test_calendar_create_requests_the_write_scope(resolver) -> None:
    component = calendar_create_component()
    wire(component, [json_response("calendar_create_response")])

    await component.create_event()

    assert resolver.requests[0].required_scopes == frozenset({CALENDAR_WRITE_SCOPE})


@pytest.mark.usefixtures("resolver")
async def test_calendar_create_rejects_an_unknown_send_updates_value() -> None:
    component = calendar_create_component(send_updates="everyone")
    wire(component, [json_response("calendar_create_response")])

    with pytest.raises(ValueError, match="send_updates must be one of"):
        await component.create_event()


# --------------------------------------------------------------------------
# Error mapping and the single reactive refresh
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("resolver")
async def test_insufficient_scope_surfaces_as_scope_missing() -> None:
    component = drive_list_component()
    wire(component, [json_response("error_scope_missing", status="403")])

    with pytest.raises(ScopeMissingError) as excinfo:
        await component.list_page()

    assert excinfo.value.code == "scope-missing"
    # The sanitized message never carries Google's own body back to the client.
    assert "insufficient authentication scopes" not in str(excinfo.value)


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_outside_the_grant_explains_the_drive_file_boundary() -> None:
    component = drive_fetch_component(file_id="file-outside-grant")
    wire(component, [json_response("error_app_not_authorized_to_file", status="403")])

    with pytest.raises(ConnectionNotAuthorizedError) as excinfo:
        await component.fetch_file()

    assert "drive.file" in excinfo.value.hint
    assert "123456" not in str(excinfo.value)


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_not_found_keeps_its_code_and_names_the_drive_file_boundary() -> None:
    component = drive_fetch_component(file_id="file-outside-grant")
    wire(component, [json_response("error_file_not_found", status="404")])

    with pytest.raises(ResourceNotFoundError) as excinfo:
        await component.fetch_file()

    assert excinfo.value.code == "resource-not-found"
    assert "file ID" in excinfo.value.hint
    assert "drive.file" in excinfo.value.hint


@pytest.mark.usefixtures("resolver")
async def test_user_rate_limit_403_surfaces_as_rate_limited() -> None:
    component = drive_list_component()
    wire(component, [json_response("error_rate_limited", status="403")])

    with pytest.raises(RateLimitedError) as excinfo:
        await component.list_page()

    assert excinfo.value.code == "rate-limited"
    assert excinfo.value.retryable is True


@pytest.mark.usefixtures("resolver")
async def test_http_429_surfaces_as_rate_limited() -> None:
    component = calendar_list_component()
    wire(component, [({"status": "429"}, b'{"error": {"code": 429, "message": "Too many requests"}}')])

    with pytest.raises(RateLimitedError):
        await component.list_page()


@pytest.mark.usefixtures("resolver")
async def test_server_error_surfaces_as_provider_unavailable() -> None:
    component = calendar_list_component()
    wire(component, [({"status": "503"}, b'{"error": {"code": 503, "message": "Backend error"}}')])

    with pytest.raises(ProviderUnavailableError) as excinfo:
        await component.list_page()

    assert excinfo.value.retryable is True


async def test_auth_rejection_retries_once_with_a_fresh_token(resolver) -> None:
    component = drive_list_component()
    http = wire(
        component,
        [json_response("error_auth_expired", status="401"), json_response("drive_list_response")],
    )

    result = await component.list_page()

    assert result.data["next_page_token"] == load_fixture("drive_list_response")["nextPageToken"]
    assert len(resolver.requests) == 2
    # The second resolution tells the host which token the provider rejected,
    # by digest only, so workers can coordinate one replacement.
    assert resolver.requests[0].rejected_token_digest is None
    assert resolver.requests[1].rejected_token_digest is not None
    assert FAKE_ACCESS_TOKEN not in resolver.requests[1].rejected_token_digest
    assert FAKE_ACCESS_TOKEN in _authorization(http.request_sequence[0])
    assert FAKE_REFRESHED_TOKEN in _authorization(http.request_sequence[-1])


async def test_auth_rejection_is_not_retried_twice(resolver) -> None:
    component = drive_list_component()
    wire(
        component,
        [
            json_response("error_auth_expired", status="401"),
            json_response("error_auth_expired", status="401"),
        ],
    )

    with pytest.raises(AuthExpiredError):
        await component.list_page()

    assert len(resolver.requests) == 2


@pytest.mark.usefixtures("resolver")
async def test_no_access_token_reaches_component_output_or_status() -> None:
    component = gmail_send_component()
    wire(component, [json_response("gmail_send_response")])

    result = await component.send_email()

    rendered = json.dumps(result.data)
    assert FAKE_ACCESS_TOKEN not in rendered
    assert FAKE_ACCESS_TOKEN not in json.dumps(component.status.data)
    logged = json.dumps(getattr(component, "_logs", []), default=str)
    assert FAKE_ACCESS_TOKEN not in logged


@pytest.mark.parametrize(
    ("factory", "fixture", "query_name"),
    [(drive_list_component, "drive_list_response", "q"), (calendar_list_component, "calendar_list_response", "q")],
)
async def test_listing_cache_is_reset_for_each_run(factory, fixture, query_name, resolver) -> None:
    component = factory()
    http = wire(component, [json_response(fixture), json_response(fixture)])
    component._pre_run_setup()
    await component.list_page()
    await component.list_page()
    assert len(http.request_sequence) == 1

    component.query = "next run"
    component.connection = "google/other"
    component._pre_run_setup()
    await component.list_page()
    assert len(http.request_sequence) == 2
    assert query_of(http.request_sequence[-1][0])[query_name] == ["next run"]
    assert resolver.requests[-1].ref.to_handle() == "google/other"


@pytest.mark.usefixtures("resolver")
@pytest.mark.parametrize("status", ["403", "429"])
async def test_rate_limit_keeps_the_provider_retry_after(status) -> None:
    component = drive_list_component()
    headers, content = json_response("error_rate_limited", status=status)
    wire(component, [({**headers, "retry-after": "17"}, content)])
    with pytest.raises(RateLimitedError) as excinfo:
        await component.list_page()
    assert excinfo.value.retry_after == 17


@pytest.mark.usefixtures("resolver")
async def test_calendar_recurrence_preserves_commas_and_sends_the_time_zone() -> None:
    component = calendar_create_component(recurrence="RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4")
    component.time_zone = "America/Los_Angeles"
    http = wire(component, [json_response("calendar_create_response")])
    await component.create_event()
    payload = json.loads(http.request_sequence[0][2])
    assert payload["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4"]
    assert payload["start"]["timeZone"] == payload["end"]["timeZone"] == "America/Los_Angeles"


@pytest.mark.usefixtures("resolver")
async def test_calendar_recurrence_without_a_time_zone_is_rejected_before_sending() -> None:
    component = calendar_create_component(recurrence=["RRULE:FREQ=WEEKLY;COUNT=4"])
    http = wire(component, [])
    with pytest.raises(ValueError, match=r"[Tt]ime [Zz]one|time_zone"):
        await component.create_event()
    assert http.request_sequence == []


@pytest.mark.usefixtures("resolver")
async def test_gmail_mime_and_attachment_work_runs_off_the_event_loop(monkeypatch) -> None:
    component = gmail_send_component()
    wire(component, [json_response("gmail_send_response")])
    build = component._build_mime_message
    loop_thread = threading.get_ident()
    worker_threads = []

    def record_thread():
        worker_threads.append(threading.get_ident())
        return build()

    monkeypatch.setattr(component, "_build_mime_message", record_thread)
    await component.send_email()
    assert worker_threads
    assert loop_thread not in worker_threads


@pytest.mark.parametrize("sizes", [(129,), (80, 80)])
async def test_oversized_attachments_are_rejected_before_reading_past_the_limit(
    flow_storage_dir, monkeypatch, sizes
) -> None:
    from lfx_google.components.google import gmail_send

    monkeypatch.setattr(gmail_send, "UPLOAD_SEND_LIMIT_BYTES", 128)
    paths = [flow_storage_dir / f"attachment-{index}.bin" for index in range(len(sizes))]
    for path, size in zip(paths, sizes, strict=True):
        path.write_bytes(b"x" * size)
    original_open = Path.open

    def refuse_oversized_read(path, *args, **kwargs):
        if path == paths[-1]:
            pytest.fail("The attachment that exceeds the remaining budget must not be read")
        return original_open(path, *args, **kwargs)

    component = gmail_send_component(attachments=[str(path) for path in paths])
    wire(component, [])
    monkeypatch.setattr(Path, "open", refuse_oversized_read)
    with pytest.raises(ValueError, match="upload size limit"):
        await component.send_email()


@pytest.mark.usefixtures("resolver")
async def test_native_drive_file_requires_export_before_downloading():
    component = drive_fetch_component()
    http = wire(component, [json_response("drive_fetch_doc_metadata")])
    with pytest.raises(InvalidRequestError, match="export format") as caught:
        await component.fetch_file()
    assert "Export MIME Type" in caught.value.hint
    assert len(http.request_sequence) == 1


@pytest.mark.usefixtures("resolver")
async def test_drive_fetch_rejects_oversized_metadata_before_downloading():
    from lfx_google.components.google.google_drive_fetch import MAX_CONTENT_BYTES

    metadata = dict(load_fixture("drive_fetch_metadata"), size=str(MAX_CONTENT_BYTES + 1))
    component = drive_fetch_component()
    http = wire(component, [({"status": "200"}, json.dumps(metadata).encode())])
    with pytest.raises(InvalidRequestError, match="content limit"):
        await component.fetch_file()
    assert len(http.request_sequence) == 1


@pytest.mark.usefixtures("resolver")
@pytest.mark.parametrize("export", [False, True])
async def test_drive_fetch_bounds_bytes_when_metadata_has_no_size(monkeypatch, export):
    monkeypatch.setattr("lfx_google.components.google.google_drive_fetch.MAX_CONTENT_BYTES", 8)
    metadata = load_fixture("drive_fetch_doc_metadata" if export else "drive_fetch_metadata")
    metadata.pop("size", None)
    component = drive_fetch_component(export_mime_type="text/plain" if export else "")
    http = wire(component, [({"status": "200"}, json.dumps(metadata).encode()), media_response(b"123456789")])
    with pytest.raises(InvalidRequestError, match="content limit"):
        await component.fetch_file()
    assert http.close_count == 1


@pytest.mark.usefixtures("resolver")
@pytest.mark.parametrize("auth_failure", [False, True])
async def test_drive_fetch_chunking_accepts_exact_limit_and_discards_partial_retry(monkeypatch, resolver, auth_failure):
    monkeypatch.setattr("lfx_google.components.google.google_drive_fetch.MAX_CONTENT_BYTES", 8)
    metadata = dict(load_fixture("drive_fetch_metadata"), size="8")
    responses = [
        ({"status": "200"}, json.dumps(metadata).encode()),
        ({"status": "206", "content-range": "bytes 0-3/8"}, b"1234"),
    ]
    if auth_failure:
        responses.extend([json_response("error_auth_expired", status="401"), media_response(b"abcdefgh")])
    else:
        responses.append(({"status": "206", "content-range": "bytes 4-7/8"}, b"5678"))
    component = drive_fetch_component()
    http = wire(component, responses)
    result = await component.fetch_file()
    assert result.data["content"] == ("abcdefgh" if auth_failure else "12345678")
    assert http.request_sequence[2][3]["range"].startswith("bytes=4-")
    assert len(resolver.requests) == (2 if auth_failure else 1)
