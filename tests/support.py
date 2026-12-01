"""Shared test helpers: an offline HTTP double and fixture loaders."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class FakeResponse:
    """Minimal stand-in for ``aiohttp.ClientResponse``."""

    body: Any
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)

    async def text(self) -> str:
        """Return the body as text (dict/list fixtures are serialised)."""
        return self.body if isinstance(self.body, str) else json.dumps(self.body)

    async def json(self) -> Any:
        """Return the body decoded as JSON."""
        return self.body if not isinstance(self.body, str) else json.loads(self.body)


@dataclass
class FakeSession:
    """Records requests and answers from a per-operation fixture map."""

    responses: dict[str, str] = field(default_factory=dict)
    status: int = 200
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def post(
        self, url: str, *, data: str = "", headers: dict | None = None, **_: Any
    ) -> FakeResponse:
        """Answer a SOAP POST by looking at the operation element in the body."""
        operation = _operation_from_envelope(data)
        self.calls.append({"method": "POST", "url": url, "data": data, "headers": headers or {}})
        if operation not in self.responses:
            raise AssertionError(f"No fixture for SOAP operation {operation!r}")
        return FakeResponse(self.responses[operation], status=self.status)

    async def get(self, url: str, *, headers: dict | None = None, **_: Any) -> FakeResponse:
        """Answer a GET by looking at the endpoint path in the URL."""
        endpoint = _endpoint_from_url(url)
        self.calls.append({"method": "GET", "url": url, "headers": headers or {}})
        if endpoint not in self.responses:
            raise AssertionError(f"No fixture for endpoint {endpoint!r} (url={url})")
        return FakeResponse(self.responses[endpoint], status=self.status)


def _operation_from_envelope(payload: str) -> str:
    """Return the SOAP operation name from an envelope body."""
    match = re.search(r"<soap:Body><([A-Za-z0-9]+)", payload)
    if not match:
        raise AssertionError(f"Not a SOAP envelope: {payload[:120]!r}")
    return match.group(1)


def _endpoint_from_url(url: str) -> str:
    """Return ``User/Login3`` style endpoint from a vendor URL."""
    match = re.search(r"/([A-Za-z]+/[A-Za-z0-9]+)/\?", url)
    if not match:
        raise AssertionError(f"Unexpected vendor URL: {url}")
    return match.group(1)


def kombine_session(**overrides):
    """Return a fake session wired to the recorded v5 e-vaskeri fixtures."""
    session = FakeSession(
        responses={
            "System/App3": load_json("kombine/app3.json"),
            "System/Localization3": load_json("kombine/localization3.json"),
            "User/Login4": load_json("kombine/login4.json"),
            "User/Home3": load_json("kombine/home3.json"),
            "Location/Live5": load_json("kombine/live5.json"),
            "User/Bookings5": load_json("kombine/bookings5.json"),
            "User/Messages1": load_json("kombine/messages1.json"),
            "User/Statement5": {"Return": 103},
            "Location/Calendar4": load_json("kombine/calendar4.json"),
        }
    )
    session.responses.update(overrides)
    return session


def load_text(path: str) -> str:
    """Read a fixture file relative to ``tests/fixtures``."""
    return (FIXTURES / path).read_text(encoding="utf-8")


def load_json(path: str) -> Any:
    """Read a JSON fixture file relative to ``tests/fixtures``."""
    return json.loads(load_text(path))


def rco_session(**overrides: str) -> FakeSession:
    """Return a fake session wired to the recorded RCO fixtures."""
    responses = {
        "GetSystemName": load_text("rco/get_system_name.xml"),
        "Login": load_text("rco/login.xml"),
        "GetUserData": load_text("rco/get_user_data.xml"),
        "ConnectToUnit": load_text("rco/connect_to_unit.xml"),
        "GetMachineGroups": load_text("rco/get_machine_groups.xml"),
        "GetSystemDate": load_text("rco/get_system_date.xml"),
        "GetUserBalance": load_text("rco/get_user_balance.xml"),
        "GetBookUserBookingCount": load_text("rco/get_book_user_booking_count.xml"),
        "GetBookUserBookings": load_text("rco/get_book_user_bookings.xml"),
        "SetBookMachineGroup": load_text("rco/set_book_machine_group.xml"),
        "GetBookingCalendarDays": load_text("rco/get_booking_calendar_days.xml"),
        "SetBookPass": load_text("rco/set_book_pass.xml"),
        "DelBookUserBookings": load_text("rco/del_book_user_bookings.xml"),
    }
    responses.update(overrides)
    return FakeSession(responses=responses)
