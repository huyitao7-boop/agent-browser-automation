from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent_browser_automation.browser.api_operations import (
    ApiCleanupPlan,
    JsonCreateOperation,
)
from agent_browser_automation.browser.auth import BrowserAuthenticationDefinition
from agent_browser_automation.browser.cleanup import CleanupPlan
from agent_browser_automation.shared.run_context import AllowedControl
from agent_browser_automation.shared.write_policy import WritePolicy

IDENTIFIER_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,127}$"


class CommandDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    executable: str = Field(min_length=1, max_length=512)
    arguments: tuple[str, ...] = ()
    working_directory: str = "."
    mode: Literal["foreground", "oneshot"] = "foreground"
    timeout_ms: int = Field(default=60_000, ge=100, le=600_000)


class HttpHealthCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["http"]
    url: str
    expected_statuses: tuple[int, ...] = (200,)
    timeout_ms: int = Field(default=2000, ge=100, le=60_000)

    @field_validator("url")
    @classmethod
    def require_http_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("health-check URL must use http or https")
        return value


class TcpHealthCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["tcp"]
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    timeout_ms: int = Field(default=2000, ge=100, le=60_000)


HealthCheck = Annotated[HttpHealthCheck | TcpHealthCheck, Field(discriminator="type")]


class RecoveryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_restart_attempts: int = Field(default=1, ge=0, le=5)


class BrowserCapabilityPolicy(BaseModel):
    """Environment-owned declaration of whether a capability has a browser route."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    capability: str = Field(min_length=1, max_length=256)
    resource_kind: str = Field(min_length=1, max_length=128)
    operation: Literal["create", "update", "delete"]
    execution_mode: Literal["browser-only"] = "browser-only"
    supported: bool
    reason: str | None = Field(default=None, min_length=1, max_length=1000)
    retention: Literal["keep", "reset-environment", "keep-or-reset-environment"] = (
        "keep-or-reset-environment"
    )
    allowed_setup_controls: tuple[AllowedControl, ...] = ()
    allowed_submit_controls: tuple[AllowedControl, ...] = ()
    demo_allow_observed_controls: bool = False

    @model_validator(mode="after")
    def require_reason_when_unsupported(self) -> "BrowserCapabilityPolicy":
        if not self.supported and self.reason is None:
            raise ValueError("unsupported browser capabilities require a reason")
        if self.supported and self.reason is not None:
            raise ValueError(
                "supported browser capabilities must not declare an unsupported reason"
            )
        return self


class ServiceDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=IDENTIFIER_PATTERN)
    management: Literal["external", "process", "command"] = "external"
    depends_on: tuple[str, ...] = ()
    start: CommandDefinition | None = None
    stop: CommandDefinition | None = None
    logs: CommandDefinition | None = None
    health: HealthCheck
    startup_timeout_ms: int = Field(default=30_000, ge=100, le=600_000)
    poll_interval_ms: int = Field(default=250, ge=50, le=10_000)
    stop_timeout_ms: int = Field(default=5000, ge=100, le=60_000)
    recovery: RecoveryPolicy = Field(default_factory=RecoveryPolicy)

    @model_validator(mode="after")
    def validate_management_commands(self) -> "ServiceDefinition":
        if self.management == "external":
            if any(command is not None for command in (self.start, self.stop, self.logs)):
                raise ValueError("external services must not declare lifecycle commands")
            return self
        if self.start is None:
            raise ValueError(f"{self.management} services require a start command")
        if self.management == "process":
            if self.start.mode != "foreground":
                raise ValueError("process service start command must use foreground mode")
            if self.stop is not None or self.logs is not None:
                raise ValueError(
                    "process services use runtime stop and captured logs, not commands"
                )
            return self
        if self.stop is None:
            raise ValueError("command services require a stop command")
        commands = (self.start, self.stop, self.logs)
        if any(command is not None and command.mode != "oneshot" for command in commands):
            raise ValueError("command service lifecycle commands must use oneshot mode")
        return self


class EnvironmentDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=IDENTIFIER_PATTERN)
    version: int = Field(default=1, ge=1)
    services: tuple[ServiceDefinition, ...] = Field(min_length=1)
    authentication: BrowserAuthenticationDefinition | None = None
    write_policy: WritePolicy | None = None
    browser_capabilities: tuple[BrowserCapabilityPolicy, ...] = ()
    cleanup_plans: tuple[CleanupPlan, ...] = ()
    json_create_operations: tuple[JsonCreateOperation, ...] = ()
    api_cleanup_plans: tuple[ApiCleanupPlan, ...] = ()

    @model_validator(mode="after")
    def validate_service_graph(self) -> "EnvironmentDefinition":
        service_ids = [service.id for service in self.services]
        if len(service_ids) != len(set(service_ids)):
            raise ValueError("service ids must be unique")
        known = set(service_ids)
        for service in self.services:
            unknown = set(service.depends_on) - known
            if unknown:
                raise ValueError(
                    f"service {service.id!r} has unknown dependencies: {sorted(unknown)}"
                )
            if service.id in service.depends_on:
                raise ValueError(f"service {service.id!r} cannot depend on itself")
        self.ordered_services()
        browser_capability_keys = [
            (item.capability, item.resource_kind, item.operation)
            for item in self.browser_capabilities
        ]
        if len(browser_capability_keys) != len(set(browser_capability_keys)):
            raise ValueError(
                "browser capabilities must have unique capability/resource-kind/operation contracts"
            )
        cleanup_keys = [
            (item.capability, item.resource_kind) for item in self.cleanup_plans
        ]
        if len(cleanup_keys) != len(set(cleanup_keys)):
            raise ValueError("cleanup plans must have unique capability/resource-kind pairs")
        operation_keys = [
            (item.capability, item.resource_kind)
            for item in self.json_create_operations
        ]
        if len(operation_keys) != len(set(operation_keys)):
            raise ValueError(
                "JSON create operations must have unique capability/resource-kind pairs"
            )
        api_cleanup_keys = [
            (item.capability, item.resource_kind) for item in self.api_cleanup_plans
        ]
        if len(api_cleanup_keys) != len(set(api_cleanup_keys)):
            raise ValueError("API cleanup plans must have unique capability/resource-kind pairs")
        operation_secret_refs = {
            item.authorization_secret_ref.value
            for item in self.json_create_operations + self.api_cleanup_plans
            if item.authorization_secret_ref is not None
        }
        if operation_secret_refs:
            if self.authentication is None:
                raise ValueError(
                    "API authorization secrets require an authentication definition"
                )
            allowed_operation_refs = {
                item.secret_ref.value
                for item in self.authentication.operation_secret_environment
            }
            if not operation_secret_refs.issubset(allowed_operation_refs):
                raise ValueError(
                    "API authorization secrets must use operation secret bindings"
                )
        return self

    def browser_capability(
        self,
        capability: str,
        resource_kind: str,
        operation: Literal["create", "update", "delete"],
    ) -> BrowserCapabilityPolicy | None:
        for item in self.browser_capabilities:
            if (
                item.capability == capability
                and item.resource_kind == resource_kind
                and item.operation == operation
            ):
                return item
        return None

    def ordered_services(self) -> tuple[ServiceDefinition, ...]:
        services = {service.id: service for service in self.services}
        visiting: set[str] = set()
        visited: set[str] = set()
        result: list[ServiceDefinition] = []

        def visit(service_id: str) -> None:
            if service_id in visited:
                return
            if service_id in visiting:
                raise ValueError("service dependencies must not contain cycles")
            visiting.add(service_id)
            service = services[service_id]
            for dependency in service.depends_on:
                visit(dependency)
            visiting.remove(service_id)
            visited.add(service_id)
            result.append(service)

        for item in self.services:
            visit(item.id)
        return tuple(result)


class ServiceStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    service_id: str
    management: Literal["external", "process", "command"]
    status: Literal["healthy", "unhealthy"]
    managed: bool
    running: bool
    pid: int | None = None
    detail: str | None = None


class EnvironmentStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    environment_id: str
    status: Literal["healthy", "unhealthy"]
    services: tuple[ServiceStatus, ...]
