import asyncio
from collections.abc import Mapping
from pathlib import Path

from pleiad.contracts import JsonObject
from pleiad.models.input import ModelClient
from pleiad.sandbox.policy import SandboxPolicy
from pleiad.sandbox.sandbox import Sandbox

from pleiad_weave.capabilities.catalog import load_capabilities, refresh_capabilities
from pleiad_weave.capabilities.mcp import load_mcp_configuration
from pleiad_weave.capabilities.resources import (
    ResourceDetail,
    ResourceKind,
    environment_detail,
    model_credentials,
    model_detail,
    redact_value,
    skill_detail,
    tool_detail,
)
from pleiad_weave.infrastructure.storage.product_models import Space, SpaceConfiguration


class ResourceCatalogService:
    """Expose host-authorized resource metadata, redacted details, and Space validation."""

    def __init__(
        self,
        *,
        models: Mapping[str, ModelClient],
        workspace: Path,
        manifest: Path,
        sandbox: Sandbox,
        sandbox_policy: SandboxPolicy,
        approval_tool_codes: frozenset[str] = frozenset(),
    ) -> None:
        """Bind host resource owners without coupling to Router or Worker assembly."""
        self.models = models
        self.workspace = workspace
        self.manifest = manifest
        self.sandbox = sandbox
        self.sandbox_policy = sandbox_policy
        self.approval_tool_codes = approval_tool_codes

    async def resources(self) -> JsonObject:
        """Read available capability metadata without exposing credential values."""
        snapshot = await refresh_capabilities(self.workspace, self.manifest, self.sandbox, self.sandbox_policy)
        values: JsonObject = {
            "models": [{"code": role, "name": model.model, "available": True} for role, model in self.models.items()],
            "tools": [snapshot.tools.resolve(code).model_dump(mode="json") for code in snapshot.tools.codes()],
            "skills": [descriptor.model_dump(mode="json") for descriptor, package in snapshot.skills.bindings.values()],
            "environments": [
                {"code": "workspace", "name": "Local workspace", "host_resource_id": "workspace", "available": True}
            ],
        }
        credentials = tuple(secret for model in self.models.values() for secret in model_credentials(model))
        redacted = redact_value(values, secrets=credentials)
        if not isinstance(redacted, dict):
            raise TypeError("Resource catalog must serialize to an object")
        return redacted

    async def resource_detail(self, kind: ResourceKind, code: str) -> ResourceDetail:
        """Read one complete resource contract with credentials masked at the host boundary."""
        credentials = tuple(secret for model in self.models.values() for secret in model_credentials(model))
        if kind == "models":
            model = self.models.get(code)
            if model is None:
                raise LookupError("The requested model is unavailable")
            return model_detail(code, model, secrets=credentials)
        if kind == "environments":
            if code != "workspace":
                raise LookupError("The requested environment is unavailable")
            return environment_detail(self.workspace, self.sandbox, self.sandbox_policy, secrets=credentials)
        if kind == "skills":
            snapshot = await asyncio.to_thread(
                load_capabilities, self.workspace, self.manifest, self.sandbox, self.sandbox_policy
            )
            if not snapshot.skills.contains(code):
                raise LookupError("The requested Skill is unavailable")
            return await asyncio.to_thread(skill_detail, snapshot.skills, code, secrets=credentials)
        snapshot = await refresh_capabilities(self.workspace, self.manifest, self.sandbox, self.sandbox_policy)
        if not snapshot.tools.contains(code):
            raise LookupError("The requested Tool is unavailable")
        tool = snapshot.tools.load(code)
        configuration = await asyncio.to_thread(load_mcp_configuration, self.workspace)
        connection = next((item for item in configuration.servers if code.startswith(f"mcp.{item.code}.")), None)
        return tool_detail(tool, self.approval_tool_codes, connection, secrets=credentials)

    async def validate_space(self, space: Space) -> None:
        """Resolve every resource reference without expanding host authorization."""
        if space.model_role not in self.models:
            raise ValueError(f"Model role is unavailable: {space.model_role}")
        if any(value != "workspace" for value in space.resource_bindings):
            raise ValueError("The Space requests a resource outside the host allowlist")
        snapshot = await refresh_capabilities(self.workspace, self.manifest, self.sandbox, self.sandbox_policy)
        for code in space.tool_codes:
            snapshot.tools.resolve(code)
        for code in space.skill_codes:
            snapshot.skills.resolve(code)

    async def validate_configuration(self, configuration: SpaceConfiguration) -> None:
        """Validate host resource references before committing a Space mutation."""
        await self.validate_space(Space(space_id="configuration-validation", **configuration.model_dump()))
