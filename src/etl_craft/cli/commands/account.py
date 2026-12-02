"""Administrator controls for registered users and service accounts."""

import argparse

from etl_craft.cli.commands.common import Command, call, configure_output, request_from
from etl_craft.cli.output import Output
from etl_craft.cli.prompts import can_prompt, password, piped_password
from etl_craft.core.enums import AccountKind, ActionName, ApiRole
from etl_craft.core.enums_ui import Accents, Theme, TimeDisplay
from etl_craft.core.errors import UsageError
from etl_craft.services.operations import accounts, personal
from etl_craft.services.operations.requests import NoInput


def _configure(parser: argparse.ArgumentParser) -> None:
    verbs = parser.add_subparsers(dest="account_verb", required=True)
    add = verbs.add_parser("add", help="Register a user or service account.")
    add.add_argument("--name", required=True, help="Unique account name used to sign in.")
    add.add_argument(
        "--kind",
        type=AccountKind,
        choices=tuple(AccountKind),
        default=AccountKind.USER,
        help="USER signs in; SERVICE authenticates with tokens (default USER).",
    )
    add.add_argument(
        "--role",
        type=ApiRole,
        choices=tuple(role for role in ApiRole if role != ApiRole.AGENT),
        required=True,
        help="Deployment role granted to the account.",
    )
    add.add_argument("--email", help="Account email; required for an email-only SSO invite.")
    add.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the temporary USER password from one piped line.",
    )
    add.add_argument(
        "--no-password",
        action="store_true",
        help="Invite by email: no password is set, and SSO binds the account at first sign-in.",
    )
    add.add_argument("--first-name")
    add.add_argument("--last-name")
    add.add_argument("--oidc-subject")
    configure_output(add)
    configure_output(
        verbs.add_parser("list", help="List account identities, never password hashes.")
    )
    for verb in ("set-role", "disable", "reset-password", "unlock"):
        sub = verbs.add_parser(verb)
        sub.add_argument("--name", required=True)
        if verb == "set-role":
            sub.add_argument(
                "--role",
                type=ApiRole,
                choices=tuple(role for role in ApiRole if role != ApiRole.AGENT),
                required=True,
            )
        configure_output(sub)

    change = verbs.add_parser(
        "change-password", help="Change your local password and end sessions."
    )
    configure_output(change)
    settings = verbs.add_parser("settings", help="Change only supplied personal preferences.")
    settings.add_argument("--theme", type=Theme, choices=tuple(Theme))
    settings.add_argument("--timezone")
    settings.add_argument("--default-project")
    settings.add_argument("--page-size", type=int)
    settings.add_argument("--time-display", type=TimeDisplay, choices=tuple(TimeDisplay))
    settings.add_argument(
        "--accents",
        type=Accents,
        choices=tuple(Accents),
        help="Mark task kinds, tags and environments with hues in the web UI (default on).",
    )
    settings.add_argument("--first-name", help="Your first name; needs Auth.Names_editable.")
    settings.add_argument("--last-name", help="Your last name; needs Auth.Names_editable.")
    configure_output(settings)


def _run(args: argparse.Namespace, out: Output) -> int:
    if args.account_verb == "change-password":
        changed = call(
            args,
            ActionName.PASSWORD_CHANGE,
            personal.ChangePassword(
                current_password=password(),
                password=password(confirm=True),
            ),
        )
        assert isinstance(changed, personal.PasswordChanged)
        out.result(changed, args.output_format, text=lambda: out.line(changed.message))
        return 0
    if args.account_verb == "settings":
        saved = call(args, ActionName.ACCOUNT_SETTINGS, request_from(args, personal.SettingsPatch))
        out.result(saved, args.output_format, text=lambda: out.line("Personal settings saved."))
        return 0
    if args.account_verb == "add":
        user = args.kind == AccountKind.USER and not args.oidc_subject and not args.no_password
        if args.password_stdin and not user:
            raise UsageError(
                f"account add {args.name!r}: --password-stdin requires a password USER account; "
                "omit --no-password and --oidc-subject and use --kind USER"
            )
        if user and not args.password_stdin and not can_prompt():
            raise UsageError(
                f"account add {args.name!r}: USER password not supplied and no local terminal; "
                "from your local CLI, pipe a temporary password with --password-stdin, "
                "or invite with --no-password --email"
            )
        secret = (
            piped_password("account add")
            if args.password_stdin
            else password(confirm=True)
            if user
            else None
        )
        request: object = request_from(args, accounts.AccountAdd, password=secret)
        done = call(args, ActionName.ACCOUNT_ADD, request)
    elif args.account_verb == "set-role":
        done = call(args, ActionName.ACCOUNT_SET_ROLE, request_from(args, accounts.AccountRole))
    elif args.account_verb == "disable":
        done = call(args, ActionName.ACCOUNT_DISABLE, request_from(args, accounts.AccountName))
    elif args.account_verb == "unlock":
        done = call(args, ActionName.ACCOUNT_UNLOCK, request_from(args, accounts.AccountName))
    elif args.account_verb == "reset-password":
        request = request_from(args, accounts.AccountPassword, password=password(confirm=True))
        done = call(args, ActionName.ACCOUNT_RESET_PASSWORD, request)
    else:
        done = call(args, ActionName.ACCOUNT_LIST, NoInput())
    assert isinstance(done, accounts.Accounts)
    out.result(
        done,
        args.output_format,
        text=lambda: out.rows(
            [
                *(
                    [("ACCOUNT", "KIND", "ROLE", "ACTIVE", "EMAIL", "FIRST_NAME", "LAST_NAME")]
                    if out.stdout.isatty()
                    else []
                ),
                *(
                    (a.name, a.kind, a.role, a.active_flag, a.email, a.first_name, a.last_name)
                    for a in done.accounts
                ),
            ]
        ),
    )
    return 0


COMMAND = Command(
    "account",
    "Manage registered accounts (admin only).",
    _run,
    _configure,
    actions=(
        ActionName.ACCOUNT_ADD,
        ActionName.ACCOUNT_SET_ROLE,
        ActionName.ACCOUNT_DISABLE,
        ActionName.ACCOUNT_RESET_PASSWORD,
        ActionName.ACCOUNT_LIST,
        ActionName.ACCOUNT_UNLOCK,
        ActionName.PASSWORD_CHANGE,
        ActionName.ACCOUNT_SETTINGS,
    ),
)
