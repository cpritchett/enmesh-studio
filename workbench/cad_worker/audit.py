"""Scoped CPython audit barrier for the passive FreeCAD reopen phase.

This is defense in depth, not a FreeCAD-wide scripting-off switch. The archive
screen remains the primary fail-closed policy, and the image/runtime must be
qualified separately.
"""

from contextlib import contextmanager
import sys

_BLOCKED = {"compile", "exec", "import", "ctypes.dlopen", "os.system",
            "subprocess.Popen", "socket.connect", "socket.bind"}


@contextmanager
def passive_reopen_guard():
    active = [True]

    def audit(event, arguments):
        if active[0] and event in _BLOCKED:
            raise RuntimeError("Dynamic Python execution is disabled during CAD inspection")

    sys.addaudithook(audit)
    try:
        yield
    finally:
        active[0] = False
