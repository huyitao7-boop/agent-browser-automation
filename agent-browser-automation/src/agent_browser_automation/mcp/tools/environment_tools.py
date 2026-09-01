from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

from agent_browser_automation.environment.models import EnvironmentStatus
from agent_browser_automation.environment.orchestrator import EnvironmentOrchestrator
from agent_browser_automation.evidence.operation import OperationEvidenceWriter
from agent_browser_automation.mcp.schemas import (
    DiscoveryRequest,
    EnvironmentLogsRequest,
    EnvironmentRequest,
    EnvironmentRestartRequest,
    ToolResult,
)
from agent_browser_automation.shared.classifications import ErrorClassification
from agent_browser_automation.shared.errors import AutomationException, ErrorDetail
from agent_browser_automation.shared.redaction import DEFAULT_REDACTOR, Redactor
from agent_browser_automation.shared.tracing import ensure_trace_id

EnvironmentPhase = Literal["inspection", "startup", "healthcheck", "recovery"]


class EnvironmentService:
    def __init__(
        self,
        orchestrator: EnvironmentOrchestrator,
        redactor: Redactor = DEFAULT_REDACTOR,
        artifact_root: Path | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.redactor = redactor
        self.evidence = (
            OperationEvidenceWriter(artifact_root) if artifact_root is not None else None
        )

    async def status(self, request: EnvironmentRequest) -> ToolResult:
        return await self._run_status_operation(
            request,
            "inspection",
            lambda: self.orchestrator.status(request.environment_id),
        )

    async def list(self, request: DiscoveryRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        try:
            environments = self.orchestrator.store.list()
        except AutomationException as exc:
            return self._error_result(request, trace_id, "inspection", exc.error)
        return self._attach(ToolResult(
            status="passed",
            phase="inspection",
            trace_id=trace_id,
            request_id=request.request_id,
            data={
                "environments": [
                    {
                        "environment_id": item.id,
                        "version": item.version,
                        "services": [
                            {
                                "service_id": service.id,
                                "management": service.management,
                                "health": service.health.model_dump(mode="json"),
                            }
                            for service in item.services
                        ],
                    }
                    for item in environments
                ]
            },
        ), "environment.list")

    async def ensure(self, request: EnvironmentRequest) -> ToolResult:
        return await self._run_status_operation(
            request,
            "startup",
            lambda: self.orchestrator.ensure(request.environment_id),
        )

    async def restart(self, request: EnvironmentRestartRequest) -> ToolResult:
        return await self._run_status_operation(
            request,
            "recovery",
            lambda: self.orchestrator.restart(
                request.environment_id, request.service_ids
            ),
        )

    async def logs(self, request: EnvironmentLogsRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        try:
            logs = await self.orchestrator.logs(
                request.environment_id, request.service_id, request.tail_lines
            )
        except AutomationException as exc:
            return self._error_result(request, trace_id, "inspection", exc.error)
        return self._attach(ToolResult(
            status="passed",
            phase="inspection",
            trace_id=trace_id,
            request_id=request.request_id,
            data=self.redactor.redact(
                {
                    "environment_id": request.environment_id,
                    "logs": {key: list(lines) for key, lines in logs.items()},
                    "tail_lines": request.tail_lines,
                }
            ),
        ), "environment.logs")

    async def _run_status_operation(
        self,
        request: EnvironmentRequest,
        phase: EnvironmentPhase,
        operation: Callable[[], Awaitable[EnvironmentStatus]],
    ) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        try:
            result = await operation()
        except AutomationException as exc:
            actual_phase: EnvironmentPhase = (
                "recovery"
                if exc.error.classification == ErrorClassification.RECOVERY_EXHAUSTED
                else "healthcheck"
                if exc.error.classification == ErrorClassification.HEALTH_CHECK_FAILED
                else phase
            )
            return self._error_result(request, trace_id, actual_phase, exc.error)
        return self._attach(ToolResult(
            status="passed",
            phase=phase,
            trace_id=trace_id,
            request_id=request.request_id,
            data=self.redactor.redact(result.model_dump(mode="json")),
        ), f"environment.{phase}")

    def _error_result(
        self,
        request: EnvironmentRequest | DiscoveryRequest,
        trace_id: str,
        phase: EnvironmentPhase,
        error: ErrorDetail,
    ) -> ToolResult:
        redacted = ErrorDetail.model_validate(
            self.redactor.redact(error.model_dump(mode="json"))
        )
        return self._attach(ToolResult(
            status="needs-review"
            if error.classification == ErrorClassification.RECOVERY_EXHAUSTED
            else "failed",
            phase=phase,
            trace_id=trace_id,
            request_id=request.request_id,
            error=redacted,
        ), f"environment.{phase}")

    def _attach(self, result: ToolResult, operation: str) -> ToolResult:
        if self.evidence is None:
            return result
        run_id, directory, manifest = self.evidence.write(
            result,
            trace_id=result.trace_id,
            request_id=result.request_id,
            operation=operation,
            passed=result.status == "passed",
        )
        return result.model_copy(
            update={
                "run_id": run_id,
                "artifact_directory": directory,
                "evidence_manifest": manifest,
            }
        )


def register_environment_tools(mcp: FastMCP, service: EnvironmentService) -> None:
    @mcp.tool()
    async def environment_list(request: DiscoveryRequest) -> ToolResult:
        """List declared environments without reading project files."""
        return await service.list(request)

    @mcp.tool()
    async def environment_status(request: EnvironmentRequest) -> ToolResult:
        """Inspect the declared services and health probes for one environment."""
        return await service.status(request)

    @mcp.tool()
    async def environment_ensure(request: EnvironmentRequest) -> ToolResult:
        """Idempotently start and health-check one declared environment."""
        return await service.ensure(request)

    @mcp.tool()
    async def environment_logs(request: EnvironmentLogsRequest) -> ToolResult:
        """Read a bounded, redacted log tail from orchestrator-managed services."""
        return await service.logs(request)

    @mcp.tool()
    async def environment_restart(request: EnvironmentRestartRequest) -> ToolResult:
        """Restart declared services with bounded health verification."""
        return await service.restart(request)

    _ = (
        environment_list,
        environment_status,
        environment_ensure,
        environment_logs,
        environment_restart,
    )


def register_task_environment_tools(mcp: FastMCP, service: EnvironmentService) -> None:
    """Register the idempotent environment controls needed by a task agent."""

    @mcp.tool()
    async def environment_status(request: EnvironmentRequest) -> ToolResult:
        """Inspect one declared environment's health."""
        return await service.status(request)

    @mcp.tool()
    async def environment_ensure(request: EnvironmentRequest) -> ToolResult:
        """Idempotently prepare one declared environment."""
        return await service.ensure(request)

    _ = environment_status, environment_ensure
