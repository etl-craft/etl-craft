"""``etl-craft deploy``: publish the project, apply its config, load its seeds, re-parse."""

import argparse
from pathlib import Path

from etl_craft.cli.commands.common import Command, call, configure_output
from etl_craft.cli.commands.config import render_sync
from etl_craft.cli.output import Output
from etl_craft.config import load_config, resolve_config_path
from etl_craft.core.enums import ActionName
from etl_craft.core.enums_config import PublishedPart
from etl_craft.core.errors import ExitCode, UsageError
from etl_craft.engine.project_files import collect
from etl_craft.services.operations.deploy import DeployInput, Deployment


def configure(parser: argparse.ArgumentParser) -> None:
    """Resolve the project directory; ``--api`` needs no Engine DB credentials."""
    parser.add_argument(
        "--plan",
        action="store_true",
        help="Run every step without writing: check the files, validate the config changes and "
        "roll them back, and list the seed tables.",
    )
    parser.add_argument(
        "--project-dir", type=Path, help="Project directory containing craft-connector.yml."
    )
    parser.add_argument(
        "--only",
        choices=("code", "connector"),
        default=None,
        help="Publish only one part of the project: `code` (keeps the last published connector) "
        "or `connector` (keeps the currently deployed code). Omit to publish both.",
    )
    configure_output(parser)


def run(args: argparse.Namespace, out: Output) -> int:
    """Send the files when the deployment publishes them, then render each step."""
    if args.project_dir is not None and args.config is not None:
        raise UsageError(
            "deploy: --project-dir and --config both given; expected one source; choose one"
        )
    only = PublishedPart(args.only.upper()) if args.only else PublishedPart.BOTH
    if args.api and only == PublishedPart.CODE:
        root = (
            args.project_dir
            if args.project_dir is not None
            else (args.config.parent if args.config is not None else Path.cwd())
        )
        files = collect(root, only=only)
    else:
        path = (
            (args.project_dir / "craft-connector.yml")
            if args.project_dir is not None
            else resolve_config_path(args.config)
        )
        args.config = path
        args.project_dir = None
        # Over the API the server publishes the files; here, only a store publishes them.
        publish = bool(args.api) or bool(load_config(path).artifacts.store)
        files = collect(path.parent, only=only) if publish else {}
    request = DeployInput(files=files, plan=args.plan, only=only)
    result = call(args, ActionName.DEPLOY, request)
    assert isinstance(result, Deployment)
    out.result(result, args.output_format, text=lambda: _render(out, result, len(request.files)))
    return ExitCode.FAILURE if result.failed else ExitCode.SUCCESS


def _render_part_note(out: Output, done: Deployment) -> None:
    if done.published_part == PublishedPart.CODE:
        out.line("connector left unchanged")
    elif done.published_part == PublishedPart.CONNECTOR:
        out.line("connector only: deployed code left unchanged")


def _render(out: Output, done: Deployment, files: int) -> None:
    if done.bundle_id is not None:
        out.line(f"published bundle {done.bundle_id}: {files} files")
    elif done.plan and files:
        out.line(f"plan: {files} files checked, not published")
    _render_part_note(out, done)
    if done.published_part != PublishedPart.CONNECTOR:
        if done.config is None:
            out.line("no config/ folder: config files skipped")
        else:
            render_sync(out, done.config, "plan" if done.plan else "apply")
            if done.config.failed:
                return
    if done.plan:
        for seed in done.seeds:
            out.line(f"seed {seed}: to load")
        return
    for load in done.seed_loads:
        out.line(load.message)
    for checked in done.reparses:
        out.line(f"{checked.pipeline_code}: re-parse {checked.status}")
        for finding in checked.findings:
            out.line(f"  {finding.file}: {finding.message}; {finding.remedy}")
    if done.catalog is not None:
        out.line(f"catalog: wrote {done.catalog.pages} page(s) to {done.catalog.folder}")
    out.line("deploy stopped at the failure above" if done.failed else "deployed")


COMMAND = Command(
    "deploy",
    "Publish the project (with Artifacts.Store), apply its config, load its seeds and re-parse "
    "its pipelines.",
    run,
    configure,
    (ActionName.DEPLOY,),
)
