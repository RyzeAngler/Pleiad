from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

from pleiad.sandbox.errors import SandboxConfigurationError
from pleiad.sandbox.models import SandboxObservation, SandboxReceipt, SandboxRequest, SandboxResult


@runtime_checkable
class SandboxBackend(Protocol):
    """Execution and recovery contract implemented by concrete sandbox runtimes."""

    @property
    def runtime(self) -> str:
        """Return the stable identifier for this sandbox backend runtime."""

    def available(self) -> bool:
        """Return whether the selected backend runtime is available in this environment."""

    async def execute(
        self, request: SandboxRequest, *, on_accept: Callable[[SandboxReceipt], Awaitable[None]] | None = None
    ) -> SandboxResult:
        """Execute one validated request and optionally emit concrete acceptance."""

    async def query(self, operation_id: str) -> SandboxObservation:
        """Inspect one previously admitted background operation by stable identity."""

    async def stop(self, receipt: SandboxReceipt) -> SandboxObservation:
        """Stop and settle one previously admitted background operation."""


class Sandbox:
    """Validate a resolved request and delegate it to one selected sandbox backend."""

    def __init__(self, backend: SandboxBackend) -> None:
        """Bind the host-selected sandbox backend without a local fallback."""
        self.backend = backend

    def available(self) -> bool:
        """Return whether the bound sandbox backend is available locally."""
        return self.backend.available()

    async def execute(
        self, request: SandboxRequest, *, on_accept: Callable[[SandboxReceipt], Awaitable[None]] | None = None
    ) -> SandboxResult:
        """Execute one request without adding a second execution timeout."""
        invalid_environment = set(request.environment) - request.policy.allowed_environment
        if invalid_environment:
            raise SandboxConfigurationError("Sandbox request contains an environment name outside its policy.")
        return await self.backend.execute(request, on_accept=on_accept)

    async def query(self, operation_id: str) -> SandboxObservation:
        """Observe one accepted background operation through the bound backend."""
        return await self.backend.query(operation_id)

    async def stop(self, receipt: SandboxReceipt) -> SandboxObservation:
        """Stop one accepted background operation through the bound backend."""
        return await self.backend.stop(receipt)
