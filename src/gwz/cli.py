from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__
from . import (
    cli_branch_stash,
    cli_diff,
    cli_local,
    cli_local_family,
    cli_log,
    cli_merge,
    cli_mutation,
    cli_read,
)
from .cli_render import render_error, render_response
from .cli_shared import (
    CliUsageError,
    CommandContext,
    CommandRegistry,
    GwzArgumentParser,
    add_global_options,
    exit_code_for_error,
    exit_code_for_response,
    global_options_parent,
    meta_kwargs,
    _is_broken_pipe,
    _silence_broken_stdout,
    validate_args,
)
from .client import Client
from .errors import GwzError, GwzOperationError
from .interrupt import Interrupt
from .protocol.generated import MergeResponse, OperationResult, PullHeadResponse, PushResponse


def build_parser() -> argparse.ArgumentParser:
    parser = GwzArgumentParser(
        prog="gwz-py",
        description="Manage GWZ multi-repository workspaces",
        allow_abbrev=False,
    )
    add_global_options(parser)
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    registry = CommandRegistry()
    register_commands(registry)
    registry.attach_to(
        subparsers,
        global_parent_factory=lambda: global_options_parent("_cmd_"),
    )
    return parser


def register_commands(registry: CommandRegistry) -> None:
    cli_read.register_commands(registry)
    cli_diff.register_commands(registry)
    cli_log.register_commands(registry)
    cli_mutation.register_commands(registry)
    cli_branch_stash.register_commands(registry)
    cli_merge.register_commands(registry)
    cli_local.register_commands(registry)
    # Last: it extends the `clone` and `merge` commands registered above.
    cli_local_family.register_commands(registry)


async def run(args: argparse.Namespace, interrupt: Interrupt | None = None) -> int:
    validate_args(args)
    handler = getattr(args, "command_handler")
    async with Client(root=args.root) as client:
        if args.ssh_timeout is not None:
            await client.configure_transport_timeout(args.ssh_timeout)
        interrupt = interrupt or Interrupt()
        context = CommandContext(
            args=args, client=client, meta=meta_kwargs(args), interrupt=interrupt
        )
        cancel = getattr(getattr(client, "bridge", None), "cancel", lambda: False)
        # These stop before their next `git`, and then say what they have done. So
        # does what works with remotes, and `cancel` is true for it.
        reports = getattr(args, "command", None) in ("commit", "tag")
        try:
            with interrupt.offered_to(lambda: cancel() or reports):
                response = await handler(context)
        except GwzOperationError as exc:
            response = _renderable_operation_response(args, exc)
            if interrupt.received and response is None:
                # Its rows say what was done. Without any, the error says all.
                response = exc.response
                if isinstance(response, OperationResult):
                    machine = args.json or getattr(args, "jsonl", False)
                    rows = response.members or machine
                    response = cli_local.clone_response_from_result(response) if rows else None
            if response is None:
                raise

    if cli_diff.is_diff_result(response):
        return response.exit_code
    if cli_log.is_log_result(response):
        return response.exit_code
    if cli_merge.is_merge_result(response):
        return response.exit_code

    machine = args.json or getattr(args, "jsonl", False)
    if not machine and cli_local_family.is_family_listing(response):
        # `gwz local list` is the one response whose human form is a table of
        # its own payload (design §8.1); the machine form is the generic
        # protocol document, so only the human side needs the hook.
        rendered = cli_local_family.render_family_listing(response)
    else:
        rendered = render_response(
            response,
            json_mode=machine,
            local_paths=getattr(args, "local", False),
            porcelain=getattr(args, "porcelain", False),
            show_transport=args.verbose,
        )
    if rendered:
        print(rendered)
    return _exit_code_for_cli_response(args, response)


def _renderable_operation_response(args: argparse.Namespace, exc: GwzOperationError) -> object | None:
    response = exc.response
    if isinstance(response, MergeResponse):
        return response
    # A failed or refused push (push plan §3.6) and a pull that lost a member say why
    # on their rows, which only the rendered response shows.
    if isinstance(response, (PullHeadResponse, PushResponse)):
        return response
    if (
        getattr(args, "command", None) == "status"
        and response is not None
        and getattr(response, "workspace_git_status", None) is not None
    ):
        return response
    return None


def _exit_code_for_cli_response(args: argparse.Namespace, response: object) -> int:
    if (
        getattr(args, "command", None) == "status"
        and getattr(response, "workspace_git_status", None) is not None
    ):
        return 0
    return exit_code_for_response(response)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    interrupt = Interrupt()
    try:
        code = asyncio.run(run(args, interrupt))
        return interrupt.end() if interrupt.received else code
    except KeyboardInterrupt:
        interrupt.received = True
        return interrupt.end()
    except (CliUsageError, GwzError) as exc:
        machine = args.json or getattr(args, "jsonl", False)
        if getattr(args, "command", None) == "log":
            return _write_log_error(exc, machine=machine, show_transport=args.verbose)
        print(
            render_error(exc, json_mode=machine, show_transport=args.verbose),
            file=sys.stdout if machine else sys.stderr,
        )
        if interrupt.received or getattr(exc, "code", None) == "Cancelled":
            return interrupt.end()
        return exit_code_for_error(exc)


def _write_log_error(
    error: BaseException, *, machine: bool, show_transport: bool
) -> int:
    stream = sys.stdout if machine else sys.stderr
    try:
        cli_log._write_and_flush(
            stream,
            render_error(error, json_mode=machine, show_transport=show_transport) + "\n",
        )
    except OSError as write_error:
        if machine and _is_broken_pipe(write_error):
            _silence_broken_stdout(stream)
            return 0
        return 1
    return cli_log.exit_code_for_log_error(error)


if __name__ == "__main__":
    raise SystemExit(main())
