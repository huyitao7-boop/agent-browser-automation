from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from enum import StrEnum

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings as FastMCPSettings

from agent_browser_automation.browser.auth import BrowserAuthenticationDefinition
from agent_browser_automation.browser.cleanup import CleanupPlan
from agent_browser_automation.browser.playwright_browser import PlaywrightBrowser
from agent_browser_automation.browser.session import BrowserSession
from agent_browser_automation.cleanup_learning.service import CleanupPublishService
from agent_browser_automation.cleanup_learning.store import CleanupDraftStore
from agent_browser_automation.config import Settings
from agent_browser_automation.diagnosis.engine import DiagnosisEngine
from agent_browser_automation.environment.health import DefaultHealthChecker
from agent_browser_automation.environment.orchestrator import EnvironmentOrchestrator
from agent_browser_automation.environment.runtime import SubprocessServiceRuntime
from agent_browser_automation.environment.store import EnvironmentStore
from agent_browser_automation.evidence.store import EvidenceStore
from agent_browser_automation.mcp.schemas import BrowserSessionRequest
from agent_browser_automation.publishing.service import PublishService
from agent_browser_automation.publishing.store import DraftStore
from agent_browser_automation.shared.paths import project_root
from agent_browser_automation.shared.resource_ledger import ResourceRecord
from agent_browser_automation.shared.secrets import SecretProvider
from agent_browser_automation.testing.compiler import TestCaseCompiler
from agent_browser_automation.workflow.matcher import WorkflowMatcher
from agent_browser_automation.workflow.store import WorkflowStore

from .tools.browser_tools import (
    BrowserSessionService,
    register_browser_tools,
    register_demo_browser_tools,
    register_exploration_tools,
    register_minimal_browser_tools,
    register_simple_browser_tools,
)
from .tools.cleanup_learning_tools import (
    CleanupLearningToolService,
    register_cleanup_learning_tools,
)
from .tools.cleanup_tools import ResourceCleanupService, register_cleanup_tools
from .tools.environment_tools import (
    EnvironmentService,
    register_environment_tools,
    register_task_environment_tools,
)
from .tools.evidence_tools import (
    EvidenceToolService,
    register_evidence_tools,
    register_task_evidence_tools,
)
from .tools.metadata_tools import register_metadata_tools
from .tools.publishing_tools import PublishingToolService, register_publishing_tools
from .tools.testing_tools import TestCaseService, register_testing_tools
from .tools.workflow_tools import (
    WorkflowService,
    register_task_workflow_tools,
    register_workflow_tools,
)

# mcp 1.29 leaves this generic forward reference unresolved on Python 3.14.
FastMCPSettings.model_rebuild()


class ServerProfile(StrEnum):
    """MCP tool surfaces for task execution, controlled exploration, and operations."""

    AGENT = "agent"
    MINIMAL = "minimal"
    DEMO = "demo"
    SIMPLE = "simple"
    TASK = "task"
    EXPLORATION = "exploration"
    OPERATIONS = "operations"


def create_server(
    settings: Settings | None = None,
    profile: ServerProfile = ServerProfile.AGENT,
) -> FastMCP:
    resolved = settings or Settings()
    store = WorkflowStore(resolved.resolved_workflow_root)
    matcher = WorkflowMatcher(store)
    environment_store = EnvironmentStore(resolved.resolved_environment_root)
    environment_runtime = SubprocessServiceRuntime(project_root())
    environment_service = EnvironmentService(
        EnvironmentOrchestrator(
            environment_store,
            environment_runtime,
            DefaultHealthChecker(),
        ),
        artifact_root=resolved.resolved_artifact_root,
    )

    browser_session_service: BrowserSessionService | None = None

    @asynccontextmanager
    async def lifespan(_: FastMCP[None]) -> AsyncGenerator[None]:
        try:
            yield None
        finally:
            if browser_session_service is not None:
                await browser_session_service.close_all()
            await environment_runtime.close()

    mcp = FastMCP(f"agent-browser-automation-{profile.value}", lifespan=lifespan)

    def browser_factory() -> PlaywrightBrowser:
        executable = resolved.resolved_browser_executable
        if executable is not None and not executable.is_file():
            raise FileNotFoundError(f"browser executable does not exist: {executable}")
        return PlaywrightBrowser(
            BrowserSession(executable_path=executable, headless=resolved.browser_headless)
        )

    def authenticated_browser_factory(
        authentication: BrowserAuthenticationDefinition,
        secret_provider: SecretProvider,
    ) -> PlaywrightBrowser:
        executable = resolved.resolved_browser_executable
        if executable is not None and not executable.is_file():
            raise FileNotFoundError(f"browser executable does not exist: {executable}")
        return PlaywrightBrowser(
            BrowserSession(executable_path=executable, headless=resolved.browser_headless),
            auth_policy=authentication.policy,
            auth_recovery=authentication.recovery,
            secret_provider=secret_provider,
        )

    service = WorkflowService(
        matcher=matcher,
        browser_factory=browser_factory,
        artifact_root=resolved.resolved_artifact_root,
        action_timeout_ms=resolved.action_timeout_ms,
        navigation_timeout_ms=resolved.navigation_timeout_ms,
        max_concurrent_runs=resolved.max_concurrent_runs,
    )
    browser_session_service = BrowserSessionService(
        browser_factory,
        resolved.action_timeout_ms,
        resolved.navigation_timeout_ms,
        max_sessions=resolved.max_browser_sessions,
        max_exploration_steps=resolved.max_exploration_steps,
        max_exploration_failures=resolved.max_exploration_failures,
        environment_store=environment_store,
        authenticated_browser_factory=authenticated_browser_factory,
        artifact_root=resolved.resolved_artifact_root,
    )
    evidence_store = EvidenceStore(resolved.resolved_artifact_root)

    async def cleanup_learning_runner(
        session_id: str,
        request_id: str,
        trace_id: str,
        plan: CleanupPlan,
        record: ResourceRecord,
        cleanup_run_id: str,
    ):
        return await browser_session_service.cleanup_resource(
            BrowserSessionRequest(
                session_id=session_id,
                request_id=request_id,
                trace_id=trace_id,
            ),
            plan,
            record,
            cleanup_run_id,
        )

    cleanup_publisher = CleanupPublishService(
        CleanupDraftStore(resolved.resolved_environment_root),
        environment_store,
        evidence_store,
        cleanup_learning_runner,
    )
    evidence_service = EvidenceToolService(evidence_store, DiagnosisEngine(evidence_store))
    if profile is ServerProfile.AGENT:
        # Keep workflow matching and exploration in one process so the browser
        # session, revision, and trajectory remain available after a miss.
        register_task_environment_tools(mcp, environment_service)
        register_task_workflow_tools(mcp, service)
        register_exploration_tools(mcp, browser_session_service)
        register_task_evidence_tools(mcp, evidence_service)
    elif profile is ServerProfile.MINIMAL:
        # A small browser-only surface for straightforward workflow-or-page
        # control tasks. It keeps declared test-write primitives but omits
        # demo relaxation, evidence, cleanup, publishing, and API tools.
        register_task_environment_tools(mcp, environment_service)
        register_task_workflow_tools(mcp, service)
        register_minimal_browser_tools(mcp, browser_session_service)
    elif profile is ServerProfile.DEMO:
        register_task_environment_tools(mcp, environment_service)
        register_task_workflow_tools(mcp, service)
        register_demo_browser_tools(mcp, browser_session_service)
    elif profile is ServerProfile.SIMPLE:
        # No Environment, authentication, persistence, or operations surface:
        # only direct localhost page control plus optional workflow replay.
        register_task_workflow_tools(mcp, service)
        register_simple_browser_tools(mcp, browser_session_service)
    elif profile is ServerProfile.TASK:
        register_task_environment_tools(mcp, environment_service)
        register_task_workflow_tools(mcp, service)
        register_task_evidence_tools(mcp, evidence_service)
    elif profile is ServerProfile.EXPLORATION:
        register_task_environment_tools(mcp, environment_service)
        register_exploration_tools(mcp, browser_session_service)
        register_task_evidence_tools(mcp, evidence_service)
    else:
        register_environment_tools(mcp, environment_service)
        register_browser_tools(mcp, browser_session_service)
        register_metadata_tools(mcp, browser_session_service)
        register_workflow_tools(mcp, service)
        register_testing_tools(
            mcp,
            TestCaseService(
                TestCaseCompiler(matcher),
                service,
                environment_service,
                environment_service.orchestrator,
            ),
        )
        register_publishing_tools(
            mcp,
            PublishingToolService(
                PublishService(
                    DraftStore(resolved.resolved_workflow_root),
                    browser_factory,
                    resolved.resolved_artifact_root,
                    resolved.action_timeout_ms,
                    resolved.navigation_timeout_ms,
                ),
                browser_session_service,
            ),
        )
        register_cleanup_learning_tools(
            mcp, CleanupLearningToolService(cleanup_publisher, browser_session_service)
        )
        register_evidence_tools(mcp, evidence_service)
        register_cleanup_tools(
            mcp,
            ResourceCleanupService(
                evidence_store, environment_store, browser_session_service
            ),
        )
    return mcp
