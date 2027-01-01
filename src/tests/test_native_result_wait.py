"""A native result wait must not hold the GIL: a failing worker needs it."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from native_helpers import (
    create_workspace_with_member,
    git,
    init_bare_repo,
    native_client,
    native_module,
)

# The scenario runs in a child process. A wait that held the GIL would freeze
# every thread in the interpreter, including this test's own timeout.
CHILD = textwrap.dedent(
    """
    import sys
    from pathlib import Path

    from gwz import _gwz_core
    from gwz.client_helpers import sources
    from gwz.protocol.codec import decode_message, encode_message
    from gwz.protocol.generated import (
        InitFromSourcesRequest,
        InvocationContext,
        RequestMeta,
        WorkspaceRef,
    )

    base = Path(sys.argv[1])
    request = InitFromSourcesRequest(
        meta=RequestMeta(
            request_id="req_result_without_gil",
            schema_version="gwz.protocol/v0",
            workspace=WorkspaceRef(root=str(base), workspace_id=None),
            selection=None,
            policy=None,
            dry_run=None,
            attribution=None,
            transport=None,
            invocation=InvocationContext(caller_cwd=str(base)),
        ),
        workspace_root=str(base / "workspace"),
        sources=sources([str(base / "missing-source")]),
        target=None,
        workspace_id=None,
    )
    native = _gwz_core.open_host()
    accepted = native.submit(
        "init_from_sources",
        "InitFromSourcesRequest",
        "InitFromSourcesResponse",
        encode_message("InitFromSourcesRequest", request),
    )
    response = decode_message("InitFromSourcesResponse", bytes(accepted))
    # The worker is held just after OperationStarted (GWZ_PY_TEST_EVENT_DELAY_MS),
    # so this wait starts before it fails, and its failure needs the GIL to build
    # the Python error.
    payload = native.operation_result(response.response.meta.operation_id)
    result = decode_message("OperationResult", bytes(payload))
    print(result.aggregate_status.name, result.errors[0].code.name)
    """
)


def test_result_wait_releases_the_gil_for_a_failing_worker(tmp_path: Path) -> None:
    native_module()
    environment = {**os.environ, "GWZ_PY_TEST_EVENT_DELAY_MS": "500"}
    try:
        child = subprocess.run(
            [sys.executable, "-c", CHILD, str(tmp_path)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("operation_result held the GIL while waiting; the failing worker deadlocked")
    assert child.returncode == 0, child.stderr
    assert child.stdout.split() == ["failed", "git_command_failed"]


def test_event_loop_keeps_running_while_a_result_is_awaited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = create_workspace_with_member(tmp_path)
    client = native_client(tmp_path)
    remote = tmp_path / "origin.git"
    init_bare_repo(remote)
    git(repo, "remote", "add", "origin", str(remote))
    asyncio.run(client.repo_sync("repos/app"))
    # The worker is held after OperationStarted, so the result wait is long.
    monkeypatch.setenv("GWZ_PY_TEST_EVENT_DELAY_MS", "1500")

    async def observe() -> tuple[bool, int]:
        stream = client.push_stream(paths=["repos/app"]).__aiter__()
        first = await stream.__anext__()
        waiting = asyncio.create_task(client.operation_result(first.operation_id))
        ticks = 0
        ready_at_start = waiting.done()
        while not waiting.done():
            await asyncio.sleep(0.01)
            ticks += 1
        await waiting
        async for _ in stream:
            pass
        return ready_at_start, ticks

    ready_at_start, ticks = asyncio.run(observe())

    # A wait that holds the GIL stops the loop: it ticks once or twice. A free
    # loop ticks some 100 times in 1.5 s, and many times even on a slow runner.
    assert not ready_at_start
    assert ticks >= 10
