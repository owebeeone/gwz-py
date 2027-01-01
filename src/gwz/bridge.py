from __future__ import annotations

import asyncio
import atexit
import contextvars
import os
import signal
import threading
import weakref
from collections.abc import AsyncIterator, Callable, Iterable
from functools import partial
from typing import Any, NamedTuple, Protocol, TypeAlias

from .errors import GwzBridgeError, GwzCoreLoadError, GwzProtocolError
from .protocol.codec import decode_message, encode_message, event_message_name, result_message_name

NativeBytePayload: TypeAlias = bytes | bytearray | memoryview
_EVENT_WAIT_TIMEOUT_MS = 30_000
# How long the end of Python waits for work that it has cancelled.
_END_TIMEOUT_MS = 1_000
_DIFF_OUTPUT_RECORD_MESSAGE = "DiffOutputRecord"
_LOG_OUTPUT_RECORD_MESSAGE = "LogOutputRecord"


class DiffLogRead(NamedTuple):
    """One `diff.output` read answer: decoded records, the always-present resume
    cursor (taut-shape D8), and the delivery state token."""

    records: list[Any]
    next_cursor: int
    state: str


class LogOutputRead(NamedTuple):
    """One bounded commit-log output read with an opaque resume cursor."""

    records: list[Any]
    next_cursor: int
    state: str


class CoreBridge(Protocol):
    async def call(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request: Any,
    ) -> Any:
        """Run one GWZ core operation and return a generated response object."""

    async def submit(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request: Any,
    ) -> Any:
        """Submit one GWZ core operation and return its accepted response."""

    def subscribe_events(self, operation_id: str) -> AsyncIterator[Any]:
        """Yield generated OperationEvent objects for a submitted operation."""

    async def operation_result(self, operation_id: str) -> Any:
        """Return the generated OperationResult for a submitted operation."""

    async def merge_operation_response(self, operation_id: str) -> Any:
        """Return the retained successful MergeResponse for an operation."""

    async def diff_log_read(
        self,
        log_id: str,
        stream_id: str,
        *,
        cursor: int | None = None,
        max_records: int | None = None,
        max_bytes: int | None = None,
        timeout_ms: int | None = None,
    ) -> DiffLogRead:
        """Read decoded DiffOutputRecords from a `diff.output` log by log_id."""

    async def diff_log_end_stream(self, log_id: str, stream_id: str) -> None:
        """End a `diff.output` reader stream (cancellation / cleanup)."""

    async def log_output_read(
        self,
        log_id: str,
        *,
        cursor: int | None = None,
        max_records: int | None = None,
    ) -> LogOutputRead:
        """Read one bounded batch of commit-log output records."""

    async def log_output_release(self, log_id: str) -> None:
        """Idempotently release a commit-log output and its temporary spool."""


class NativeHost(Protocol):
    """What one bridge owns: its connections, its running work and its records."""

    def close(self, timeout_ms: int | None = None) -> bool:
        """Take no more work on, cancel what runs, wait for its end, and close the connections."""

    def call(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request_bytes: bytes,
    ) -> NativeBytePayload:
        """Run one native gwz-core operation and return encoded response bytes."""

    def submit(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request_bytes: bytes,
    ) -> NativeBytePayload:
        """Submit one native gwz-core operation and return encoded accepted response bytes."""

    def subscribe_events(self, operation_id: str) -> Iterable[NativeBytePayload]:
        """Return encoded OperationEvent records for a submitted operation."""

    def wait_events(
        self,
        operation_id: str,
        after_sequence: int,
        timeout_ms: int,
    ) -> tuple[Iterable[NativeBytePayload], bool]:
        """Block until new encoded OperationEvent records or operation completion."""

    def operation_result(self, operation_id: str) -> NativeBytePayload:
        """Return encoded OperationResult bytes for a submitted operation."""

    def try_operation_result(self, operation_id: str) -> NativeBytePayload | None:
        """Return encoded OperationResult bytes if a submitted operation is complete."""

    def merge_operation_response(self, operation_id: str) -> NativeBytePayload:
        """Return encoded retained MergeResponse bytes for a successful merge."""

    def diff_log_read(
        self,
        log_id: str,
        stream_id: str,
        cursor: int | None,
        max_records: int | None,
        max_bytes: int | None,
        timeout_ms: int | None,
    ) -> tuple[Iterable[NativeBytePayload], int, str]:
        """Read encoded DiffOutputRecord payloads, the resume cursor, and state."""

    def diff_log_end_stream(self, log_id: str, stream_id: str) -> None:
        """End a `diff.output` reader stream."""

    def log_output_read(
        self,
        log_id: str,
        cursor: int | None,
        max_records: int | None,
    ) -> tuple[Iterable[NativeBytePayload], int, str]:
        """Read encoded LogOutputRecord payloads, cursor, and state."""

    def log_output_release(self, log_id: str) -> None:
        """Release a commit-log output spool."""


class NativeModule(Protocol):
    def open_host(self, keep_operations: int | None, keep_connections: bool) -> NativeHost:
        """Return a new host. A test's stand-in may be one itself instead."""


async def _in_thread(function: Callable[..., Any], *arguments: Any) -> Any:
    """As `asyncio.to_thread`, but the end of Python does not wait for the thread."""
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[Any] = loop.create_future()

    def tell(give: Callable[[Any], None], outcome: Any) -> None:
        if not answer.done():
            give(outcome)

    def run() -> None:
        try:
            given = (answer.set_result, function(*arguments))
        except BaseException as error:
            given = (answer.set_exception, error)
        try:
            loop.call_soon_threadsafe(tell, *given)
        except RuntimeError:
            pass  # Nobody waits: the loop is closed.

    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(run,), name="gwz", daemon=True).start()
    return await answer


def _at_end(bridge: weakref.ref[NativeCoreBridge]) -> None:
    """Python ends. What the threads of the bridge do must not go on without it."""
    living = bridge()
    if living is not None:
        living._end(_END_TIMEOUT_MS)


def _terminal_is_ours() -> bool:
    """False in the background of a script; see `Interrupt` in gwz-cli/src/interrupt.rs."""
    return os.isatty(0) or signal.getsignal(signal.SIGINT) != signal.SIG_IGN


class NativeCoreBridge:
    """gwz-core in this process, through its PyO3 extension.

    The bridge owns its connections, its running work and the records of its operations,
    until `close`.

    `keep_operations` is how many operations that have ended can still be asked for their
    events and results: the last ones, or all with None. It should not be less than how many
    run at once, or one can be forgotten before its result is read. `keep_connections` is whether an
    operation may use the connections of an earlier one. It signs in again over them, and
    they are closed after a minute without use.
    """

    def __init__(
        self,
        native: NativeModule | None = None,
        *,
        keep_operations: int | None = 100,
        keep_connections: bool = True,
    ) -> None:
        if native is None:
            try:
                from . import _gwz_core
            except ImportError as exc:
                raise GwzCoreLoadError(
                    "gwz._gwz_core is not installed yet; pass a custom bridge for tests "
                    "or build the native gwz-core extension"
                ) from exc
            native = _gwz_core
        if keep_operations is not None and keep_operations < 1:
            raise ValueError("keep_operations must be at least 1, or None to keep all")
        # A test's stand-in may not have these.
        open_host = getattr(native, "open_host", None)
        self._host: Any = native if open_host is None else open_host(keep_operations, keep_connections)
        self._make_cancel = getattr(native, "Cancel", None)
        # The `Cancel` of each running call, by itself, and of each submitted
        # operation that is not known to have ended nor cancelled, by its ID.
        self._running: dict[Any, Any] = {}
        at_end = partial(_at_end, weakref.ref(self))
        atexit.register(at_end)
        weakref.finalize(self, atexit.unregister, at_end).atexit = False

    def _end(self, timeout_ms: int | None = None) -> None:
        close = getattr(self._host, "close", None)
        if close is not None:
            close(timeout_ms)

    async def close(self) -> None:
        """End everything that runs, as by `cancel`, and close the connections.

        Returns when all has ended. Later calls are refused. The records of its
        operations can be read on.
        """
        await _in_thread(self._end)

    def cancel(self) -> bool:
        """End the calls and operations of this bridge that run `git` or work with remotes.

        They start nothing more, and report what they have done, or fail, with the
        code `Cancelled`; later calls are not affected. Returns whether there was
        such a call. One that waits for a server returns at once, and one that is at work
        with a repository in a folder when that is done.
        """
        ended = [cancel.cancel() for cancel in list(self._running.values())]
        # An operation can end without anyone who reads its events or its result.
        self._running = {
            key: cancel for key, cancel in self._running.items() if not isinstance(key, str)
        }
        return any(ended)

    async def call(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request: Any,
    ) -> Any:
        """Run one method. If this is cancelled, so is the method, as by `cancel`.

        `CancelledError` then comes once the method has returned.
        """
        request_bytes = encode_message(request_message, request)
        cancel = None if self._make_cancel is None else self._make_cancel()
        programs = () if cancel is None else (cancel, _terminal_is_ours())
        work = asyncio.ensure_future(
            _in_thread(
                self._host.call,
                method,
                request_message,
                response_message,
                request_bytes,
                *programs,
            )
        )
        if cancel is not None:
            self._running[cancel] = cancel
        try:
            response_bytes = await asyncio.shield(work)
        except asyncio.CancelledError:
            if cancel is not None and cancel.cancel():
                await asyncio.gather(work, return_exceptions=True)
            else:
                work.cancel()
            raise
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise _native_bridge_error(f"native bridge call failed for {method}", exc) from exc
        finally:
            self._running.pop(cancel, None)
        return decode_message(response_message, _bytes(response_bytes, response_message))

    async def submit(
        self,
        method: str,
        request_message: str,
        response_message: str,
        request: Any,
    ) -> Any:
        request_bytes = encode_message(request_message, request)
        cancel = None if self._make_cancel is None else self._make_cancel()
        try:
            submit = getattr(self._host, "submit")
            response_bytes = await _in_thread(
                submit,
                method,
                request_message,
                response_message,
                request_bytes,
                *(() if cancel is None else (cancel,)),
            )
        except AttributeError:
            return await self.call(method, request_message, response_message, request)
        except asyncio.CancelledError:
            if cancel is not None:
                cancel.cancel()
            raise
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise _native_bridge_error(f"native bridge submit failed for {method}", exc) from exc
        response = decode_message(response_message, _bytes(response_bytes, response_message))
        if cancel is not None:
            self._running[response.response.meta.operation_id] = cancel
        return response

    def subscribe_events(self, operation_id: str) -> AsyncIterator[Any]:
        """The events of an operation. If waiting for one is cancelled, so is the
        operation, as by `cancel`. `CancelledError` then comes once it has ended.
        """

        # `cancel` drops it from `_running`; a later asyncio cancel still has to wait.
        cancel = self._running.get(operation_id)

        async def _events() -> AsyncIterator[Any]:
            message_name = event_message_name()
            if not hasattr(self._host, "wait_events"):
                for item in await self._event_bytes(operation_id):
                    yield decode_message(message_name, _bytes(item, message_name))
                return

            next_sequence = 0
            while True:
                try:
                    event_bytes, complete = await self._wait_event_bytes(operation_id, next_sequence)
                except asyncio.CancelledError:
                    self._running.pop(operation_id, None)
                    ended = cancel is None or not cancel.cancel()
                    while not ended:
                        _, ended = await self._wait_event_bytes(operation_id, 2**63 - 1)
                    raise
                for item in event_bytes:
                    event = decode_message(message_name, _bytes(item, message_name))
                    if event.sequence < next_sequence:
                        continue
                    next_sequence = event.sequence + 1
                    yield event
                if complete:
                    self._running.pop(operation_id, None)
                    return

        return _events()

    async def _event_bytes(self, operation_id: str) -> list[NativeBytePayload]:
        try:
            return await _in_thread(lambda: list(self._host.subscribe_events(operation_id)))
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native event subscription failed for {operation_id}: {exc}"
            ) from exc

    async def _wait_event_bytes(
        self,
        operation_id: str,
        after_sequence: int,
    ) -> tuple[list[NativeBytePayload], bool]:
        try:
            wait_events = getattr(self._host, "wait_events")
            event_bytes, complete = await _in_thread(
                wait_events,
                operation_id,
                after_sequence,
                _EVENT_WAIT_TIMEOUT_MS,
            )
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native event wait failed for {operation_id}: {exc}"
            ) from exc
        return list(event_bytes), bool(complete)

    async def operation_result(self, operation_id: str) -> Any:
        try:
            result_bytes = await _in_thread(self._host.operation_result, operation_id)
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native operation result lookup failed for {operation_id}: {exc}"
            ) from exc
        self._running.pop(operation_id, None)
        return decode_message(result_message_name(), _bytes(result_bytes, result_message_name()))

    async def merge_operation_response(self, operation_id: str) -> Any:
        message_name = "MergeResponse"
        try:
            response_bytes = await _in_thread(
                self._host.merge_operation_response,
                operation_id,
            )
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native merge response lookup failed for {operation_id}: {exc}"
            ) from exc
        return decode_message(message_name, _bytes(response_bytes, message_name))

    async def diff_log_read(
        self,
        log_id: str,
        stream_id: str,
        *,
        cursor: int | None = None,
        max_records: int | None = None,
        max_bytes: int | None = None,
        timeout_ms: int | None = None,
    ) -> DiffLogRead:
        try:
            records, next_cursor, state = await _in_thread(
                self._host.diff_log_read,
                log_id,
                stream_id,
                cursor,
                max_records,
                max_bytes,
                timeout_ms,
            )
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native diff.output read failed for {log_id}/{stream_id}: {exc}"
            ) from exc
        decoded = [
            decode_message(
                _DIFF_OUTPUT_RECORD_MESSAGE,
                _bytes(item, _DIFF_OUTPUT_RECORD_MESSAGE),
            )
            for item in records
        ]
        return DiffLogRead(records=decoded, next_cursor=int(next_cursor), state=str(state))

    async def diff_log_end_stream(self, log_id: str, stream_id: str) -> None:
        try:
            await _in_thread(self._host.diff_log_end_stream, log_id, stream_id)
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise GwzBridgeError(
                f"native diff.output end_stream failed for {log_id}/{stream_id}: {exc}"
            ) from exc

    async def log_output_read(
        self,
        log_id: str,
        *,
        cursor: int | None = None,
        max_records: int | None = None,
    ) -> LogOutputRead:
        try:
            records, next_cursor, state = await _in_thread(
                self._host.log_output_read,
                log_id,
                cursor,
                max_records,
            )
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise _native_bridge_error(
                f"native log output read failed for {log_id}", exc
            ) from exc
        decoded = [
            decode_message(
                _LOG_OUTPUT_RECORD_MESSAGE,
                _bytes(item, _LOG_OUTPUT_RECORD_MESSAGE),
            )
            for item in records
        ]
        return LogOutputRead(
            records=decoded,
            next_cursor=int(next_cursor),
            state=str(state),
        )

    async def log_output_release(self, log_id: str) -> None:
        try:
            await _in_thread(self._host.log_output_release, log_id)
        except GwzBridgeError:
            raise
        except Exception as exc:
            raise _native_bridge_error(
                f"native log output release failed for {log_id}", exc
            ) from exc


def _bytes(value: NativeBytePayload, message_name: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    raise GwzProtocolError(
        f"native bridge returned {type(value).__name__} for {message_name}; expected bytes-like payload"
    )


def _native_bridge_error(prefix: str, error: BaseException) -> GwzBridgeError:
    meta_bytes = getattr(error, "response_meta_cbor", None)
    response_meta = decode_message("ResponseMeta", _bytes(meta_bytes, "ResponseMeta")) if meta_bytes is not None else None
    return GwzBridgeError(
        f"{prefix}: {error}",
        code=getattr(error, "code", None),
        member_id=getattr(error, "member_id", None),
        member_path=getattr(error, "member_path", None),
        target_kind=getattr(error, "target_kind", None),
        detail=getattr(error, "detail", None),
        machine_message=getattr(error, "machine_message", None),
        record_context=getattr(error, "record_context", None),
        response_meta=response_meta,
    )
