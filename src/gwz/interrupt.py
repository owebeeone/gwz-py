"""What a Ctrl-C does to the command line. `gwz-cli/src/interrupt.rs` is its model."""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Interrupt:
    """The Ctrl-C of one run."""

    def __init__(self) -> None:
        # One typed while a program has the terminal reaches only that program,
        # and the core then reports `Cancelled`.
        self.received = False

    @contextmanager
    def offered_to(self, listener: Callable[[], bool]) -> Iterator[None]:
        """Calls `listener` on a Ctrl-C; the handler from before runs if it returns false.

        A second Ctrl-C ends the process. One that is ignored, as in the
        background of a script, stays ignored.
        """
        before = signal.getsignal(signal.SIGINT)
        if not callable(before):
            yield
            return

        def handler(number: int, frame: object) -> None:
            if self.received:
                raise KeyboardInterrupt
            self.received = True
            if not listener():
                before(number, frame)

        signal.signal(signal.SIGINT, handler)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, before)

    def end(self) -> int:
        """Ends the process as one that died of Ctrl-C, or gives the exit code that says so."""
        sys.stdout.flush()
        if os.name != "nt":
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            # A shell that runs a script must have had the signal itself to stop
            # it; `0` is the group that the terminal would have sent it to.
            os.kill(os.getpid() if self.received else 0, signal.SIGINT)
        return 130
