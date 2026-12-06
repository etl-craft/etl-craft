"""Start a sync in an external tool, follow it, and copy its log into the attempt log."""

import json
import os
import time
import urllib.error
import urllib.request

from etl_craft.scripting import PermanentError, ScriptResult, ScriptTask, TransientError

FINISHED = {"succeeded", "failed", "cancelled"}


def run(task: ScriptTask) -> ScriptResult:
    """Start or resume the connection's sync; fail unless it succeeds."""
    base = os.environ["SYNC_API_URL"].rstrip("/")
    token = os.environ["SYNC_API_TOKEN"]
    connection = task.input_params["connection_id"]
    poll_seconds = task.input_params.get("poll_seconds", 30)

    def call(method, path):
        request = urllib.request.Request(
            base + path, method=method, headers={"Authorization": f"Bearer {token}"}
        )
        # Messages name the method, path and status only: never the token or the full URL.
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 429 or error.code >= 500:
                raise TransientError(
                    f"sync API {method} {path}: HTTP {error.code}; retry after it recovers"
                ) from None
            raise PermanentError(
                f"sync API {method} {path}: HTTP {error.code}; check the connection id "
                "and the token's access"
            ) from None
        except urllib.error.URLError as error:
            raise TransientError(
                f"sync API {method} {path}: {error.reason}; retry when it is reachable"
            ) from None

    # A retry finds the sync an earlier attempt started, instead of starting a second one.
    running = call("GET", f"/connections/{connection}/jobs?status=running")["jobs"]
    job = running[0] if running else call("POST", f"/connections/{connection}/sync")
    task.logger.info(
        "sync job %s for %s: %s", job["id"], connection, "resumed" if running else "started"
    )
    status, seen = None, 0
    while True:
        job = call("GET", f"/jobs/{job['id']}")
        if job["status"] != status:
            status = job["status"]
            task.logger.info("sync job %s: %s", job["id"], status)
        lines = call("GET", f"/jobs/{job['id']}/logs?offset={seen}")["lines"]
        for line in lines:
            task.logger.info("[sync] %s", line)
        seen += len(lines)
        if status in FINISHED:
            break
        time.sleep(poll_seconds)
    if status != "succeeded":
        raise PermanentError(
            f"sync job {job['id']} for {connection}: {status}; read the [sync] lines above, "
            "fix the connection in the tool, then rerun this task"
        )
    return ScriptResult(row_count=job.get("rows_synced"), variables={"sync_job_id": job["id"]})
