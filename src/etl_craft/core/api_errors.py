"""Reconstruct safe API refusals for both task and command clients."""

import json
from collections.abc import Iterator

from etl_craft.core.errors import (
    ConfirmationRequiredError,
    EtlCraftError,
    ResumeChoiceRequiredError,
    ServerError,
    UsageError,
)

# Statuses a proxy answers when no API copy could take the request.
GATEWAY_STATUSES = frozenset({502, 503, 504})


def response_error(status: int, body: bytes, url: str) -> EtlCraftError:
    """Rebuild the API's error class from its exit code, so local and remote exits match."""
    try:
        document = json.loads(body)
    except ValueError:
        document = None
    if isinstance(document, dict) and isinstance(document.get("message"), str):
        code = document.get("exit_code")
        classes = {int(cls.exit_code): cls for cls in _subclasses(EtlCraftError)}
        cls = classes.get(code, ServerError) if isinstance(code, int) else ServerError
        if cls is ConfirmationRequiredError:
            targets = document.get("targets")
            listed = (
                tuple(t for t in targets if isinstance(t, str)) if isinstance(targets, list) else ()
            )
            return ConfirmationRequiredError(document["message"], listed)
        if cls is ResumeChoiceRequiredError:
            raw_ticks = document.get("missed_ticks")
            ticks = (
                tuple(t for t in raw_ticks if isinstance(t, str))
                if isinstance(raw_ticks, list)
                else ()
            )
            pipeline = document.get("pipeline_code")
            return ResumeChoiceRequiredError(
                document["message"],
                pipeline_code=pipeline if isinstance(pipeline, str) else "",
                missed_ticks=ticks,
            )
        return cls(document["message"])
    if isinstance(document, dict) and "detail" in document:
        return UsageError(f"{url} refused the request (HTTP {status}): {document['detail']}")
    if status in GATEWAY_STATUSES:
        return ServerError(
            f"{url} answered HTTP {status} from a proxy, not etl-craft: the API was unreachable or "
            "restarting; retry, and check the API pods and the proxy if it persists"
        )
    return ServerError(f"{url} answered HTTP {status} without an etl-craft error; check the URL")


def _subclasses(cls: type[EtlCraftError]) -> Iterator[type[EtlCraftError]]:
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)
