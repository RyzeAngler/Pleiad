import fcntl
import os
from pathlib import Path
from typing import Protocol

from pleiad.errors.base import SystemFault


class OwnerLock(Protocol):
    """Exclusive workspace ownership lock acquired by one active service process."""

    @property
    def held(self) -> bool:
        """Return whether this process currently holds the exclusive owner lock."""

    def acquire(self) -> None:
        """Acquire exclusive non-blocking ownership or raise SystemFault when busy."""

    def release(self) -> None:
        """Release the exclusive lock when held."""


class FileOwnerLock:
    """POSIX advisory file lock enforcing single-owner workspace access."""

    def __init__(self, path: Path) -> None:
        """Bind the lock file path without opening the descriptor yet."""
        self.path = path
        self.descriptor: int | None = None

    @property
    def held(self) -> bool:
        """Return whether this instance currently holds an open exclusive lock."""
        return self.descriptor is not None

    def acquire(self) -> None:
        """Acquire the process owner lock before recovering or accepting work."""
        if self.descriptor is not None:
            return
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            os.close(descriptor)
            raise SystemFault("weave.workspace_in_use", "Another service owns this workspace.") from error
        except OSError:
            os.close(descriptor)
            raise
        self.descriptor = descriptor

    def release(self) -> None:
        """Close the lock descriptor and release exclusive ownership."""
        if self.descriptor is None:
            return
        descriptor = self.descriptor
        self.descriptor = None
        os.close(descriptor)
