"""Handler metadata and ownership through the agent API; never through an Engine DB engine."""

import base64
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from etl_craft import __version__
from etl_craft.agent.client import AgentClient
from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import ActionName, AgentReport, SqlAction
from etl_craft.core.erasure import ErasureFilter, ErasureReport
from etl_craft.core.errors import AgentApiRetryExhaustedError, ServerError
from etl_craft.core.items import ItemRecord, ItemState
from etl_craft.core.protection import (
    ProtectionCandidates,
    ProtectionMatches,
    ProtectionPage,
    ProtectionReport,
)
from etl_craft.core.upload_copy import verified_upload
from etl_craft.core.uploads import UploadFile, UploadInfo
from etl_craft.engine.event_files import AdmittedFile
from etl_craft.engine.repository.business_rules import RuleRunBinding
from etl_craft.engine.resource_locks import confirm_stale, holder_tag
from etl_craft.engine.task_store import RuleEnding, TargetPublication, TargetState, TaskState
from etl_craft.engine.timestamp_windows import TimestampWindow, WindowDefinition
from etl_craft.services.operations.agent_models import AgentTask
from etl_craft.services.operations.serialization import decode, from_json
from etl_craft.warehouse.connection import release_task_warehouse

logger = logging.getLogger(__name__)

BUNDLE_PATHS = 1000
"""Paths one bundle request names; the API answers with as many as its batch holds."""


@dataclass
class RemoteTaskStore:
    """The HTTP implementation of the same task store the local provider supplies.

    ``confirm`` stops a stale holder's tagged warehouse statements from this agent, which
    holds the warehouse credentials the API tier does not need.
    """

    client: AgentClient
    attempt_id: int
    confirm: Callable[[str], None]
    holder_id: str
    held: set[int] = field(default_factory=set)
    contracts: dict[str, TargetState] = field(default_factory=dict)
    erasure_inputs: dict[int, tuple[ErasureFilter, ...]] = field(default_factory=dict, repr=False)
    files_dir: Path = field(default_factory=Path.cwd)

    def protection_read(self, target: str, cursor: int = 0) -> ProtectionPage:
        """Only the server's fenced store can expose this target's immutable event pages."""
        from etl_craft.core.protection import validate_cursor

        validate_cursor(cursor)
        return from_json(
            ProtectionPage,
            self.call(
                replace(
                    self.request(AgentReport.PROTECTION_READ),
                    target=target,
                    protection_cursor=cursor,
                )
            ),
        )

    def protection_match(self, target: str, candidates: ProtectionCandidates) -> ProtectionMatches:
        """Never retain candidates or receive keyed identities from the host."""
        candidates.__post_init__()
        return from_json(
            ProtectionMatches,
            self.call(
                replace(
                    self.request(AgentReport.PROTECTION_READ),
                    target=target,
                    protection_candidates=candidates,
                )
            ),
        )

    def protection_event(self, target: str, report: ProtectionReport) -> str:
        """Use the same bounds as the local store before sending hash-only evidence."""
        report.__post_init__()
        result = self.call(
            replace(
                self.request(AgentReport.PROTECTION_EVENT),
                target=target,
                protection=report,
            )
        )
        if not isinstance(result, str):
            raise ServerError(
                f"attempt {self.attempt_id}, target {target}: invalid "
                "protection request id; upgrade agent and server "
                "together"
            )
        return result

    def scratch_leftovers(self, target: str) -> tuple[str, ...]:
        """List recorded scratch leftovers for this locked target."""
        result = self.call(replace(self.request(AgentReport.SCRATCH_LEFTOVERS), target=target))
        if not isinstance(result, list) or not all(isinstance(item, str) for item in result):
            raise ServerError(
                f"attempt {self.attempt_id}, target {target}: invalid scratch leftovers reply; "
                "upgrade agent and server together"
            )
        return tuple(result)

    def record_scratch_leftover(
        self,
        target: str,
        scratch_object: str,
        *,
        dropped: bool = False,
        error_message: str | None = None,
    ) -> None:
        """Record a failed scratch drop or its later cleanup on this locked target."""
        self.call(
            replace(
                self.request(AgentReport.SCRATCH_EVENT),
                target=target,
                scratch_object=scratch_object,
                scratch_dropped=dropped,
                error_message=error_message,
            )
        )

    def locked_erasure_inputs(self, key: int) -> tuple[ErasureFilter, ...]:
        """Read the registered filters accompanying the current target lock."""
        if key not in self.erasure_inputs:
            raise ServerError(
                "target lock omitted erasure inputs; upgrade the API and agent together"
            )
        return self.erasure_inputs[key]

    def erase_written(self, target: str) -> ErasureReport:
        """Return only the host's HMAC/count report for this script's target."""
        # The host reserves the warehouse itself, and cannot open a DuckDB file held here.
        release_task_warehouse()
        # The supervisor owns the task deadline while the host finishes its deletion pass.
        reply = self.client.call(
            ActionName.AGENT_REPORT,
            replace(self.request(AgentReport.ERASURE), target=target),
            timeout=None,
        )
        return from_json(ErasureReport, reply.data)

    def upload_files(self) -> tuple[UploadFile, ...]:
        """Stream and hash-check each file before giving a script its local cache path."""
        uploads = decode(tuple[UploadInfo, ...], self.call(self.request(AgentReport.UPLOADS)))
        assert isinstance(uploads, tuple)
        assert all(isinstance(upload, UploadInfo) for upload in uploads)
        root = self.files_dir / "uploads" / str(self.attempt_id)
        return tuple(
            verified_upload(
                root,
                upload,
                self.client.upload_content(upload.upload_id, self.attempt_id, __version__),
            )
            for upload in uploads
        )

    def validation_result(self, upload_id: int, reason: str | None) -> None:
        """Send the validator's per-file outcome through its fenced task report."""
        self.call(
            replace(
                self.request(AgentReport.UPLOAD_VALIDATION),
                upload_id=upload_id,
                error_message=reason,
            )
        )

    def event_file_candidates(self, wait_code: str) -> tuple[AdmittedFile, ...]:
        """Read the files the named wait admitted in this run through the fenced report."""
        reply = decode(
            tuple[AdmittedFile, ...],
            self.call(replace(self.request(AgentReport.EVENT_FILES), wait_code=wait_code)),
        )
        assert isinstance(reply, tuple)
        return reply

    def event_file_result(
        self, wait_code: str, path: str, digest: tuple[str, int], reason: str | None
    ) -> None:
        """Send the validator's per-file outcome through its fenced task report."""
        self.call(
            replace(
                self.request(AgentReport.EVENT_FILE_RESULT),
                wait_code=wait_code,
                file_path=path,
                sha256=digest[0],
                size_bytes=digest[1],
                error_message=reason,
            )
        )

    @property
    def session_tag(self) -> str:
        """Tag every connection with its admitted attempt identity."""
        return holder_tag(self.holder_id)

    def request(self, operation: AgentReport) -> AgentTask:
        """Bind every sub-operation to the exact attempt and package version."""
        return AgentTask(
            version=__version__,
            attempt_id=self.attempt_id,
            operation=operation,
        )

    def call(self, request: AgentTask) -> object:
        """Leave all ownership and lifecycle decisions at the API tier."""
        return self.client.call(ActionName.AGENT_REPORT, request).data

    def state(self, sql_action: str | None = None) -> TaskState:
        """Read the admitted task's metadata, checkpoints and related writers."""
        state = from_json(TaskState, self.call(self.request(AgentReport.STATE)))
        if (
            state.target is not None
            and state.contract is not None
            and sql_action not in {SqlAction.CREATE_TABLE, SqlAction.SETUP_TABLE}
        ):
            self.contracts[state.target.lower()] = state.contract
        return state

    def target(self, target: str) -> TargetState:
        """Read only the locked target's published contract."""
        if target.lower() in self.contracts:
            return self.contracts[target.lower()]
        return from_json(
            TargetState, self.call(replace(self.request(AgentReport.TARGET), target=target))
        )

    def publish(self, publication: TargetPublication) -> None:
        """Publish the contract after the warehouse commit, under owned target fencing."""
        self.call(replace(self.request(AgentReport.PUBLISH), publication=publication))

    def watermark(self, start: str, end: str) -> None:
        """Report a staged range; only the successful ending advances the checkpoint."""
        self.call(
            replace(self.request(AgentReport.WATERMARK), watermark_from=start, watermark_to=end)
        )

    def window(self, definition: WindowDefinition) -> TimestampWindow:
        """Admit the window at the API tier under the source-start fence."""
        return from_json(
            TimestampWindow,
            self.call(replace(self.request(AgentReport.WATERMARK), window=definition)),
        )

    def items(self) -> ItemState:
        """Read item evidence through the API tier, including previous task attempts."""
        return from_json(ItemState, self.call(self.request(AgentReport.ITEMS)))

    def prepare_items(self, keys: tuple[str, ...]) -> None:
        """Send one bounded registration batch instead of one API call per queued key."""
        self.call(replace(self.request(AgentReport.ITEM_PREPARE), item_keys=keys))

    def item_event(self, event: ItemRecord) -> ItemRecord:
        """Retry the same report identity without duplicating immutable evidence."""
        return from_json(
            ItemRecord,
            self.call(
                replace(
                    self.request(AgentReport.ITEM_EVENT),
                    item=event,
                )
            ),
        )

    def begin_rule(self, rule_id: int) -> RuleRunBinding:
        """Bind one of this task's rules to its recorded run."""
        return from_json(
            RuleRunBinding,
            self.call(replace(self.request(AgentReport.RULE_BEGIN), rule_id=rule_id)),
        )

    def rule_keys(self, rule_id: int) -> set[str]:
        """Read only flags for the admitted task's rule."""
        result = self.call(replace(self.request(AgentReport.RULE_KEYS), rule_id=rule_id))
        if not isinstance(result, list) or any(not isinstance(key, str) for key in result):
            raise ServerError(
                "agent rule keys: expected a list of strings; upgrade the API and agent together"
            )
        return set(result)

    def end_rule(self, ending: RuleEnding) -> None:
        """Commit the rule's keys and ending through its fenced task service."""
        self.call(replace(self.request(AgentReport.RULE_END), rule_ending=ending))

    @contextmanager
    def hold(self, key: int, name: str, wait_seconds: float) -> Iterator[None]:
        """Hold a shared resource without retaining a server connection between calls."""
        if key in self.held:
            yield
            return
        request = replace(
            self.request(AgentReport.LOCK),
            lock_key=key,
            lock_wait_seconds=min(wait_seconds if wait_seconds > 0 else 30, 30),
        )
        while True:
            result = self.client.call(ActionName.AGENT_REPORT, request, timeout=35).data
            if not isinstance(result, dict):
                raise ServerError(f"{name}: expected a lock answer; check the API version")
            stale = result.get("stale_holder")
            if result.get("acquired") is True:
                break
            if not isinstance(stale, str) or stale == request.confirmed_holder:
                raise ServerError(f"{name}: expected acquired ownership; check the API version")
            confirm_stale(self.confirm, name, stale)
            request = replace(request, confirmed_holder=stale)
        self.held.add(key)
        self.contracts.clear()
        completed = False
        prior_error: BaseException | None = None
        try:
            inputs = result.get("erasure_inputs")
            if inputs is not None:
                if not isinstance(inputs, list):
                    raise ServerError(f"{name}: expected erasure inputs; check the API version")
                self.erasure_inputs[key] = tuple(from_json(ErasureFilter, item) for item in inputs)
            yield
            completed = True
        except BaseException as exc:
            prior_error = exc
            raise
        finally:
            self.held.remove(key)
            self.erasure_inputs.pop(key, None)
            self.contracts.clear()
            if not completed:
                confirm_stale(self.confirm, name, self.holder_id, prior_error=prior_error)
            try:
                self.call(replace(self.request(AgentReport.UNLOCK), lock_key=key))
            except AgentApiRetryExhaustedError as error:
                logger.warning(
                    "attempt %s: release of %s (lock %s) could not be confirmed; "
                    "the holder's lease will expire: %s",
                    self.attempt_id,
                    name,
                    key,
                    error,
                )

    def project(self, config: ConnectorConfig, bundle_id: str) -> ConnectorConfig:
        """Download only this attempt's bundle through the API, retaining host credentials."""
        from etl_craft.config.project import pinned_config
        from etl_craft.engine.project_files import materialize

        answer = self.call(self.request(AgentReport.BUNDLE))
        if not isinstance(answer, dict) or answer.get("bundle_id") != bundle_id:
            raise ServerError(
                f"attempt {self.attempt_id}: bundle identity differs; expected "
                f"{bundle_id}; refresh the claim and inspect the API"
            )
        project = answer.get("project")
        if not isinstance(project, str) or not project:
            raise ServerError(
                f"bundle {bundle_id}: no owning project in the manifest; expected its project "
                "code; upgrade the server to the agent's version"
            )
        files = answer.get("files")
        if not isinstance(files, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in files.items()
        ):
            raise ServerError(
                f"bundle {bundle_id}: invalid manifest; expected paths and "
                f"hashes; check the API version"
            )

        names = list(files)
        fetched: dict[str, bytes] = {}

        def read(name: str) -> bytes:
            # The manifest is read in order: one request brings this file and those after it.
            if name not in fetched:
                start = names.index(name)
                fetched.update(self.bundle_files(names[start : start + BUNDLE_PATHS]))
            return fetched.pop(name)

        root = materialize(bundle_id, files, read)
        return pinned_config(config, root / "craft-connector.yml", project)

    def bundle_files(self, paths: list[str]) -> dict[str, bytes]:
        """Read the first path, and as many of the rest as the API's batch holds, in order."""
        value = self.call(replace(self.request(AgentReport.BUNDLE), bundle_paths=tuple(paths)))
        content = value.get("content") if isinstance(value, dict) else None
        if (
            not isinstance(content, dict)
            or paths[0] not in content
            or not set(content) <= set(paths)
            or not all(isinstance(v, str) for v in content.values())
        ):
            raise ServerError(
                f"attempt {self.attempt_id}, file {paths[0]}: invalid bundle answer; expected "
                "base64 content for the requested paths; upgrade the API and agent together"
            )
        try:
            return {path: base64.b64decode(data, validate=True) for path, data in content.items()}
        except ValueError as error:
            raise ServerError(
                f"attempt {self.attempt_id}, files from {paths[0]}: invalid encoding; expected "
                f"base64; restore the bundle's artifacts"
            ) from error
