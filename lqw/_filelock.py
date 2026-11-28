"""Cross-platform advisory file locking (POSIX fcntl.flock + Windows msvcrt.locking)."""
from __future__ import annotations

import os
from typing import IO, Any

if os.name == "nt":
    import msvcrt

    LOCK_SH = 1
    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def flock(fd_or_file: int | IO[Any], operation: int) -> None:
        fd = fd_or_file if isinstance(fd_or_file, int) else fd_or_file.fileno()
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if operation & LOCK_UN:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                mode = msvcrt.LK_NBLCK if (operation & LOCK_NB) else msvcrt.LK_LOCK
                msvcrt.locking(fd, mode, 1)
        except OSError:
            if operation & LOCK_UN:
                return
            raise
        finally:
            try:
                os.lseek(fd, pos, os.SEEK_SET)
            except OSError:
                pass
else:
    import fcntl as _fcntl

    LOCK_SH = _fcntl.LOCK_SH
    LOCK_EX = _fcntl.LOCK_EX
    LOCK_NB = _fcntl.LOCK_NB
    LOCK_UN = _fcntl.LOCK_UN

    def flock(fd_or_file: int | IO[Any], operation: int) -> None:
        _fcntl.flock(fd_or_file, operation)
