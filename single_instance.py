"""Only one Forever Flip Sync runs at a time: two copies shared the state file and uploaded every scan
twice. A second start asks the running one to show its window, and ends.

Windows: a named mutex and an event. Linux: a datagram socket in the abstract namespace, named for the
user. Only one process can bind the name, the system frees it when that process ends however it ends,
and a second start sends it one datagram to ask for the window."""

from __future__ import annotations

import errno
import os
import socket
import sys

# Keep the mutex shared with installed copies, which may still be running during an update.
NAME = "ForeverFlipSync"
ALREADY_EXISTS = 183
ACCESS_DENIED = 5


class Instance:
    """`first`: this is the only copy. `asked()`: another start asked for the window since the last look."""

    def __init__(self, name: str = NAME):
        self.first, self.mutex, self.event, self.kernel = True, None, None, None
        self.sock, self.address = None, None
        if sys.platform.startswith("linux"):
            self._linux(name)
            return
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = kernel.CreateEventW.restype = wintypes.HANDLE
        kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel = kernel
        self.mutex = kernel.CreateMutexW(None, False, f"Local\\{name}.mutex")
        # A copy run as administrator owns a mutex this one may not even open: no handle, error 5.
        self.first = ctypes.get_last_error() not in (ALREADY_EXISTS, ACCESS_DENIED)
        self.event = kernel.CreateEventW(None, False, False, f"Local\\{name}.show")  # auto-reset

    def _linux(self, name: str) -> None:
        self.address = f"\0{name}-{os.getuid()}"
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.sock.setblocking(False)
            self.sock.bind(self.address)
        except OSError as error:
            # Bound by the running copy. Any other failure (no AF_UNIX) leaves this one running alone.
            self.first = error.errno != errno.EADDRINUSE

    def ask_to_show(self) -> bool:
        """Asks the running copy for its window. False when Windows does not let this one reach it."""
        if self.kernel is not None:
            return bool(self.event and self.kernel.SetEvent(self.event))
        if self.sock is not None and not self.first:
            try:
                self.sock.sendto(b"show", self.address)
            except OSError:  # the first copy has just ended
                pass
        return True

    def asked(self) -> bool:
        if self.sock is not None and self.first:
            seen = False
            while True:
                try:
                    self.sock.recv(16)
                    seen = True
                except OSError:  # nothing more waiting
                    return seen
        return bool(self.event) and self.kernel.WaitForSingleObject(self.event, 0) == 0

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        for handle in (self.mutex, self.event):
            if handle:
                self.kernel.CloseHandle(handle)
        self.mutex = self.event = None
