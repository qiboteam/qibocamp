"""Reports sent from this server straight to another, with a ticket of the other.

The dashboard used to relay an upload: download the whole zip from the
server the report is on, then send it to the other — twice the transfer,
through the slowest link, often an SSH tunnel to a laptop. Instead, it asks
the destination for a ticket (`POST /api/uploads/tickets`: one upload, for
the signed-in user, within minutes) and hands it to this server, which
streams the zip there as it writes it. The user's own token never leaves
the dashboard.

This server makes a request where it is told: only to an `http(s)` address,
without following redirects, with nothing but the zip and the ticket, and
answering only what the destination said of the upload — not its pages.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from qibocamp.reports.bundle import Entry, stream_zip

# A report weighs what its data do: no limit on the transfer itself.
TIMEOUT = httpx.Timeout(30.0, read=None, write=None)
TICKET_HEADER = "X-Upload-Ticket"


class PushUnreachable(Exception):
    """The destination could not be reached from here: the dashboard relays instead."""


class PushRefused(Exception):
    """The destination answered, and did not take the report."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Pushed:
    id: str
    name: str


def destination_address(url: str) -> str:
    """The base address of a destination, refused unless plainly `http(s)://host[:port][/path]`."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The destination must be an http or https address.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("The destination must be a plain address, without credentials or query.")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def _detail(response: httpx.Response) -> str:
    """What the destination said, briefly: its `detail`, when it gave one."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    said = detail if isinstance(detail, str) else response.reason_phrase or ""
    return " ".join(said.split())[:300]


def push_report(
    entries: Iterable[Entry],
    url: str,
    ticket: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> Pushed:
    """Stream the zip of `entries` to the destination at `url`, with its `ticket`."""
    server = destination_address(url)
    headers = {"Content-Type": "application/zip", TICKET_HEADER: ticket}
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=transport) as client:
            response = client.post(f"{server}/api/uploads", content=stream_zip(entries), headers=headers)
    except httpx.HTTPError as error:
        raise PushUnreachable(f"{server} could not be reached from this server: {error}") from error
    if response.status_code != 200:
        raise PushRefused(response.status_code, _detail(response))
    try:
        body = response.json()
        return Pushed(id=str(body["id"]), name=str(body["name"]))
    except (ValueError, KeyError, TypeError) as error:
        raise PushRefused(502, "The destination did not answer as a Qibocamp server.") from error
