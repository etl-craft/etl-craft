"""The agent's outbound protocol client, authenticated only by its agent token."""

import json
import logging
import os
import random
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request
from uuid import uuid4

from etl_craft.config.remote import server_url
from etl_craft.core.api_errors import GATEWAY_STATUSES, response_error
from etl_craft.core.enums import ActionName, AgentReport
from etl_craft.core.errors import AgentApiRetryExhaustedError, ServerError, UsageError
from etl_craft.core.http_client import open_request
from etl_craft.services.operations.actions import ACTIONS
from etl_craft.services.operations.agent_models import (
    AgentClaim,
    AgentLog,
    AgentReply,
    AgentRequest,
    AgentTask,
)
from etl_craft.services.operations.serialization import encode, from_json

logger = logging.getLogger(__name__)
# Giving up on a start report fails the attempt, so it gets the time a lock request does.
START_SECONDS = 35
# Reads, plus reports the server recognises when repeated: LOCK (a live attempt gets its
# own lock again), CANCEL and EXITED. START keeps one exchange: a repeat could overtake a trigger
# that is still admitting its child run.
_READ_REPORTS = frozenset(
    {
        AgentReport.BUNDLE,
        AgentReport.CANCEL,
        AgentReport.EVENT_FILES,
        AgentReport.EXITED,
        AgentReport.ITEMS,
        AgentReport.LOCK,
        AgentReport.PROTECTION_READ,
        AgentReport.RULE_KEYS,
        AgentReport.SCRATCH_LEFTOVERS,
        AgentReport.STATE,
        AgentReport.TARGET,
        AgentReport.UPLOADS,
    }
)

_KEYED_REPORTS = frozenset(
    {
        AgentReport.UNLOCK,
        AgentReport.END,
        AgentReport.ERASURE,
        AgentReport.ALERT,
        AgentReport.UPLOAD_VALIDATION,
        AgentReport.EVENT_FILE_RESULT,
        AgentReport.ITEM_PREPARE,
        AgentReport.ITEM_EVENT,
        AgentReport.PROTECTION_EVENT,
        AgentReport.WATERMARK,
        AgentReport.PUBLISH,
        AgentReport.RULE_BEGIN,
        AgentReport.RULE_END,
        AgentReport.SCRATCH_EVENT,
    }
)


def _failure(error: Exception, wait: float | None) -> str:
    """Name a transport failure; a timeout also says how long the API had to answer."""
    name = type(error).__name__
    if not isinstance(error, TimeoutError) or wait is None:
        return name
    return f"{name}: no answer within {wait:.3g} s"


class AgentClient:
    """Use the same action table and error documents as every other interface."""

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        deadline: Callable[[AgentRequest], float | None] | None = None,
    ) -> None:
        """Require a token explicitly; an agent never reads a person's stored session."""
        self.url = server_url(url)
        self.deadline = deadline
        self.token = token or os.environ.get("ETL_CRAFT_TOKEN")
        if not self.token:
            raise UsageError(
                "agent requires ETL_CRAFT_TOKEN; issue a distinct "
                "`token create --role agent` credential"
            )

    def call(
        self, name: ActionName, request: AgentRequest, *, timeout: float | None = 5
    ) -> AgentReply:
        """Reuse the same payload on a safe retry while ownership permits the exchange."""
        if isinstance(request, AgentClaim) and request.request_key is None:
            request = replace(
                request, request_key=uuid4().hex, proposed_credential=secrets.token_urlsafe(32)
            )
        if (
            isinstance(request, AgentTask)
            and request.operation in _KEYED_REPORTS
            and request.request_key is None
        ):
            request = replace(request, request_key=uuid4().hex)
        if (
            name
            in {
                ActionName.AGENT_REGISTER,
                ActionName.AGENT_DEREGISTER,
                ActionName.AGENT_LOG,
                ActionName.AGENT_RENEW,
            }
            and request.request_key is None
        ):
            request = replace(request, request_key=uuid4().hex)
        message = self._message(name, request)
        replayable = request.request_key is not None or (
            isinstance(request, AgentTask) and request.operation in _READ_REPORTS
        )
        if not replayable:
            return self._exchange(message, timeout)
        attempt = request.attempt_id if isinstance(request, (AgentTask, AgentLog)) else None
        action = f"{name} {request.operation}" if isinstance(request, AgentTask) else name
        reserve = (
            1.0
            if isinstance(request, AgentTask) and request.operation == AgentReport.UNLOCK
            else 0.0
        )
        return self._retry(
            message, timeout, action, attempt, lambda: self._deadline(request, reserve)
        )

    def _deadline(self, request: AgentRequest, reserve: float) -> float | None:
        deadline = self.deadline(request) if self.deadline is not None else None
        return None if deadline is None else deadline - reserve

    def _message(self, name: ActionName, request: AgentRequest) -> Request:
        """Serialize the request once before any network call."""
        action = ACTIONS[name]
        assert action.path is not None and action.method is not None
        return Request(
            self.url + action.path,
            method=action.method,
            data=json.dumps(encode(request)).encode(),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
        )

    def _exchange(self, message: Request, timeout: float | None) -> AgentReply:
        """Keep legacy unkeyed mutations on a single exchange."""
        try:
            return self._read(message, timeout)
        except HTTPError as error:
            raise response_error(error.code, error.read(65536), self.url) from error
        except (URLError, OSError, IncompleteRead) as error:
            raise ServerError(self._unavailable(_failure(error, timeout))) from error

    def _retry(
        self,
        message: Request,
        timeout: float | None,
        action: str,
        attempt: int | None,
        deadline: Callable[[], float | None],
    ) -> AgentReply:
        """Retry gateway or connection failures until the current budget is spent."""
        started = time.monotonic()
        fallback = started + 45.0
        calls = 0
        delay = 0.25
        detail = "lease budget exhausted"
        while True:
            budget = self._remaining(deadline, fallback)
            if budget <= 0:
                raise AgentApiRetryExhaustedError(
                    f"{self._unavailable(detail)}; tried for {time.monotonic() - started:.2f}s "
                    f"across {calls} call(s)"
                )
            calls += 1
            wait = budget if timeout is None else min(budget, timeout)
            try:
                return self._read(message, wait)
            except HTTPError as error:
                response = response_error(error.code, error.read(65536), self.url)
                if error.code not in GATEWAY_STATUSES or not isinstance(response, ServerError):
                    raise response from error
                detail = f"HTTP {error.code}"
            except (URLError, OSError, IncompleteRead) as error:
                detail = _failure(error, wait)
                if timeout is not None and isinstance(error, TimeoutError):
                    timeout *= 2  # A read that always needs longer would otherwise never end.
            remaining = self._remaining(deadline, fallback)
            if remaining > 0:
                logger.warning("agent retry %s attempt_id=%s after %s", action, attempt, detail)
                time.sleep(min(random.uniform(delay / 2, delay), remaining))
                delay = min(2.0, delay * 2)

    @staticmethod
    def _remaining(deadline: Callable[[], float | None], fallback: float) -> float:
        end = deadline()
        return (fallback if end is None else end) - time.monotonic()

    def _unavailable(self, detail: str) -> str:
        return (
            f"{self.url}: agent API unavailable ({detail}); restore the API or network, or run "
            "`etl-craft doctor` on its host if it only answers slowly"
        )

    def _read(self, message: Request, timeout: float | None) -> AgentReply:
        """Read one response without losing the transport error classification."""
        with open_request(message, timeout) as response:
            body = response.read(16 * 1024 * 1024 + 1)
        if len(body) > 16 * 1024 * 1024:
            raise ServerError(f"{self.url}: agent response exceeds 16 MiB; check the API")
        try:
            return from_json(AgentReply, json.loads(body))
        except ValueError as error:
            raise ServerError(
                f"{self.url}: agent response is not JSON; check the API address"
            ) from error

    def upload_content(self, upload_id: int, attempt_id: int, version: str) -> Iterator[bytes]:
        """Read only this attempt's upload stream, never host paths or storage secrets."""
        query = urlencode({"attempt_id": attempt_id, "version": version})
        message = Request(
            f"{self.url}/api/v1/agent/uploads/{upload_id}/content?{query}",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/octet-stream"},
        )
        try:
            with open_request(message, 30) as response:
                while chunk := response.read(65536):
                    yield chunk
        except HTTPError as error:
            raise response_error(error.code, error.read(65536), self.url) from error
        except (URLError, OSError, IncompleteRead) as error:
            raise ServerError(
                f"upload {upload_id}, attempt {attempt_id}: API stream interrupted "
                f"({type(error).__name__}); expected complete recorded bytes; restore "
                "the API or network and retry"
            ) from error
