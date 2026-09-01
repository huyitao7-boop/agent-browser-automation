import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict

from agent_browser_automation.browser.api_operations import ApiCleanupPlan
from agent_browser_automation.browser.auth import BrowserAuthenticationDefinition
from agent_browser_automation.browser.browser_api import (
    ApiCleanupBrowserAPI,
    AuthenticationBrowserAPI,
    BrowserAPI,
    CleanupBrowserAPI,
    JsonCreateBrowserAPI,
    ResourceLedgerBrowserAPI,
)
from agent_browser_automation.browser.cleanup import CleanupPlan
from agent_browser_automation.environment.store import EnvironmentStore
from agent_browser_automation.mcp.schemas import (
    BrowserAssertRequest,
    BrowserAuthPrepareRequest,
    BrowserAuthRecoverRequest,
    BrowserClickRequest,
    BrowserFillTextRequest,
    BrowserNavigateRequest,
    BrowserScrollRequest,
    BrowserSelectRequest,
    BrowserSessionRequest,
    BrowserSessionStartRequest,
    BrowserSimpleSubmitRequest,
    BrowserSubmitRequest,
    BrowserTestWriteAdvanceRequest,
    BrowserTestWriteBeginRequest,
    BrowserTestWriteClickRequest,
    BrowserTestWriteFillRequest,
    BrowserTestWriteSelectComboboxRequest,
    BrowserTestWriteSelectRadioRequest,
    BrowserTestWriteSubmitRequest,
    MetadataTableCreateRequest,
    NextAction,
    ToolResult,
)
from agent_browser_automation.shared.artifacts import ArtifactWriter
from agent_browser_automation.shared.classifications import ErrorClassification
from agent_browser_automation.shared.errors import (
    AutomationException,
    ErrorDetail,
    automation_error,
)
from agent_browser_automation.shared.evidence_manifest import EvidenceStatus
from agent_browser_automation.shared.redaction import DEFAULT_REDACTOR, Redactor
from agent_browser_automation.shared.resource_ledger import ResourceRecord
from agent_browser_automation.shared.run_context import (
    RiskLevel,
    RunContext,
    WriteAuthorization,
    normalized_origin,
)
from agent_browser_automation.shared.secrets import (
    EnvironmentVariableSecretProvider,
    SecretProvider,
    TransientSecretProvider,
)
from agent_browser_automation.shared.tracing import create_run_id, ensure_trace_id
from agent_browser_automation.workflow.action import (
    AdvanceAction,
    AssertAction,
    Assertion,
    ClickAction,
    ExploreClickAction,
    FillTextAction,
    NavigateAction,
    ObserveAction,
    ScrollAction,
    SelectAction,
    SelectComboboxAction,
    SelectRadioAction,
    SimpleSubmitAction,
    SubmitAction,
    TargetSpec,
    WebAction,
    WriteIntent,
)
from agent_browser_automation.workflow.explorer import ReadonlyExplorer
from agent_browser_automation.workflow.result import ActionResult, PageObservation
from agent_browser_automation.workflow.trajectory_recorder import (
    TrajectoryEvent,
    TrajectoryRecorder,
)


@dataclass
class ManagedBrowserSession:
    browser: BrowserAPI
    origin: str
    run_id: str
    recorder: TrajectoryRecorder
    revision: int = 0
    environment_id: str | None = None
    authentication_enabled: bool = False
    authentication_origins: tuple[str, ...] = ()
    authentication: BrowserAuthenticationDefinition | None = None
    transient_secrets: TransientSecretProvider | None = None
    auth_frozen: bool = False
    authenticated: bool = False
    test_write_started: bool = False
    test_write_active: bool = False
    write_authorization: WriteAuthorization | None = None
    write_resource_kind: str | None = None
    write_idempotency_key: str | None = None
    write_expected_postcondition: str | None = None
    latest_observation: PageObservation | None = None
    exploration_observation_ready: bool = False
    artifacts: ArtifactWriter | None = None
    artifact_status: EvidenceStatus = "running"
    exploration_steps: int = 0
    consecutive_exploration_failures: int = 0
    auth_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    exploration_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class AuthPreparationAuditAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = "auth_prepare"
    environment_id: str


class AuthPreparationAuditResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str = "prepared"
    credential_kinds: tuple[str, ...]
    single_use: bool = True


class AuthRecoveryAuditAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = "auth_recover"
    environment_id: str


class CleanupAuditAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = "resource_cleanup"
    environment_id: str
    resource_kind: str


class MetadataTableCreateAuditAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = "metadata_table_create"
    resource_kind: str
    resource_name: str
    database_schema: str


AuthenticatedBrowserFactory = Callable[
    [BrowserAuthenticationDefinition, SecretProvider], AuthenticationBrowserAPI
]
SecretProviderFactory = Callable[[dict[str, str]], SecretProvider]
def _environment_secret_provider(bindings: dict[str, str]) -> SecretProvider:
    return EnvironmentVariableSecretProvider(bindings)


class BrowserSessionService:
    def __init__(
        self,
        browser_factory: Callable[[], BrowserAPI],
        action_timeout_ms: int,
        navigation_timeout_ms: int,
        max_sessions: int = 4,
        max_exploration_steps: int = 20,
        max_exploration_failures: int = 3,
        redactor: Redactor = DEFAULT_REDACTOR,
        environment_store: EnvironmentStore | None = None,
        authenticated_browser_factory: AuthenticatedBrowserFactory | None = None,
        secret_provider_factory: SecretProviderFactory = _environment_secret_provider,
        artifact_root: Path | None = None,
    ) -> None:
        self.browser_factory = browser_factory
        self.action_timeout_ms = action_timeout_ms
        self.navigation_timeout_ms = navigation_timeout_ms
        self.max_sessions = max_sessions
        self.max_exploration_steps = max_exploration_steps
        self.max_exploration_failures = max_exploration_failures
        self.redactor = redactor
        self.environment_store = environment_store
        self.authenticated_browser_factory = authenticated_browser_factory
        self.secret_provider_factory = secret_provider_factory
        self.artifact_root = Path(artifact_root) if artifact_root is not None else None
        self.explorer = ReadonlyExplorer()
        self._sessions: dict[str, ManagedBrowserSession] = {}

    async def start(self, request: BrowserSessionStartRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        if len(self._sessions) >= self.max_sessions:
            return self._failure(
                request,
                trace_id,
                ErrorClassification.BROWSER_ERROR,
                "browser session quota is exhausted",
                max_sessions=self.max_sessions,
            )
        try:
            origin = normalized_origin(request.url)
            session_id = uuid4().hex
            run_id = create_run_id()
            authentication = self._authentication_for(request)
            if authentication is None:
                browser = self.browser_factory()
                transient_secrets = None
            else:
                assert self.authenticated_browser_factory is not None
                fallback = self.secret_provider_factory(authentication.secret_bindings())
                transient_secrets = TransientSecretProvider(
                    fallback,
                    tuple(authentication.secret_bindings()),
                    authentication.recovery_secret_refs(),
                )
                browser = self.authenticated_browser_factory(authentication, transient_secrets)
            managed_redactor = browser.redactor
            managed = ManagedBrowserSession(
                browser=browser,
                origin=origin,
                run_id=run_id,
                recorder=TrajectoryRecorder(managed_redactor),
                environment_id=request.environment_id,
                authentication_enabled=authentication is not None,
                authentication_origins=(
                    authentication.allowed_origins if authentication is not None else ()
                ),
                authentication=authentication,
                transient_secrets=transient_secrets,
            )
            await managed.browser.start()
            self._sessions[session_id] = managed
            action = NavigateAction(url=request.url, expected_revision=0)
            result = await managed.browser.execute(action, self._context(request, managed))
            managed.recorder.append(action, result)
            managed.revision = result.revision_after
            self._remember_observation(managed, result)
            self._update_auth_state(managed, result)
            if result.status == "failed":
                if (
                    result.error is not None
                    and result.error.classification == ErrorClassification.AUTHENTICATION_REQUIRED
                    and managed.authentication_enabled
                ):
                    return ToolResult(
                        status="failed",
                        phase="authentication",
                        trace_id=trace_id,
                        request_id=request.request_id,
                        run_id=run_id,
                        data={
                            "session_id": session_id,
                            "environment_id": request.environment_id,
                            "auth_frozen": True,
                        },
                        error=self._redact_error(managed, result.error),
                        next_action=NextAction(
                            type="browser_auth_recover",
                            message=(
                                "The session is frozen. Invoke the explicit trusted "
                                "authentication recovery flow."
                            ),
                        ),
                    )
                await self._discard(session_id)
                return ToolResult(
                    status="failed",
                    phase="execution",
                    trace_id=trace_id,
                    request_id=request.request_id,
                    run_id=run_id,
                    error=self._redact_error(managed, result.error),
                )
            return ToolResult(
                status="passed",
                phase="inspection",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=run_id,
                data={
                    "session_id": session_id,
                    "allowed_origin": origin,
                    "observation": result.observation.model_dump(mode="json")
                    if result.observation
                    else None,
                },
            )
        except (AutomationException, ValueError) as exc:
            error = (
                exc.error
                if isinstance(exc, AutomationException)
                else automation_error(ErrorClassification.VALIDATION_ERROR, str(exc)).error
            )
            return ToolResult(
                status="failed",
                phase="safety",
                trace_id=trace_id,
                request_id=request.request_id,
                error=error,
            )

    async def start_simple(self, request: BrowserSessionStartRequest) -> ToolResult:
        if request.environment_id is not None or not self._is_loopback_url(request.url):
            return self._failure(
                request,
                ensure_trace_id(request.trace_id),
                ErrorClassification.ORIGIN_NOT_ALLOWED,
                "simple browser sessions only allow a loopback URL without an environment",
            )
        return await self.start(request)

    async def prepare_authentication(self, request: BrowserAuthPrepareRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        if (
            not managed.authentication_enabled
            or managed.environment_id is None
            or managed.authentication is None
            or managed.transient_secrets is None
        ):
            return self._failure(
                request,
                trace_id,
                ErrorClassification.POLICY_DENIED,
                "browser session has no trusted authentication configuration",
                session_id=request.session_id,
            )
        async with managed.auth_lock:
            if not managed.auth_frozen:
                return self._failure(
                    request,
                    trace_id,
                    ErrorClassification.INTERACTION_DENIED,
                    "credentials can only be prepared for a frozen browser session",
                    session_id=request.session_id,
                )
            references = {
                item.kind: item.secret_ref.value
                for item in managed.authentication.recovery.credentials
            }
            if set(references) != {"identifier", "password"}:
                return self._failure(
                    request,
                    trace_id,
                    ErrorClassification.POLICY_DENIED,
                    "prompt credentials require one identifier and one password binding",
                    environment_id=managed.environment_id,
                )
            values = {
                references["identifier"]: request.identifier.get_secret_value(),
                references["password"]: request.password.get_secret_value(),
            }
            try:
                for value in values.values():
                    managed.browser.redactor.register_sensitive_value(value)
                managed.transient_secrets.replace(values)
            except (AutomationException, ValueError) as exc:
                error = (
                    exc.error
                    if isinstance(exc, AutomationException)
                    else automation_error(
                        ErrorClassification.SECRET_ACCESS_DENIED,
                        "prompt credentials cannot be safely prepared",
                    ).error
                )
                return ToolResult(
                    status="failed",
                    phase="authentication",
                    trace_id=trace_id,
                    request_id=request.request_id,
                    run_id=managed.run_id,
                    error=self._redact_error(managed, error),
                )
            audit_result = AuthPreparationAuditResult(credential_kinds=("identifier", "password"))
            managed.recorder.append(
                AuthPreparationAuditAction(environment_id=managed.environment_id),
                audit_result,
            )
            return ToolResult(
                status="passed",
                phase="authentication",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=managed.run_id,
                data={
                    "session_id": request.session_id,
                    "environment_id": managed.environment_id,
                    "prepared": True,
                    "credential_kinds": ["identifier", "password"],
                    "lifetime": "next-recovery-attempt-or-session-close",
                },
            )

    async def recover_authentication(self, request: BrowserAuthRecoverRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        if (
            not managed.authentication_enabled
            or managed.environment_id is None
            or not isinstance(managed.browser, AuthenticationBrowserAPI)
        ):
            return self._failure(
                request,
                trace_id,
                ErrorClassification.POLICY_DENIED,
                "browser session has no trusted authentication configuration",
                session_id=request.session_id,
            )
        async with managed.auth_lock:
            try:
                result = await managed.browser.recover_authentication(
                    self._context(
                        request,
                        managed,
                        workflow_id="browser.authentication.recovery",
                        max_risk=RiskLevel.AUTHENTICATION,
                        allowed_origins=managed.authentication_origins,
                    )
                )
            finally:
                if managed.transient_secrets is not None:
                    managed.transient_secrets.clear()
        self._update_auth_state(managed, result)
        managed.recorder.append(
            AuthRecoveryAuditAction(environment_id=managed.environment_id), result
        )
        managed.revision = result.revision_after
        self._remember_observation(managed, result)
        return ToolResult(
            status=result.status,
            phase="authentication",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "environment_id": managed.environment_id,
                "auth_frozen": (result.observation.auth_frozen if result.observation else None),
                "action_result": managed.browser.redactor.redact(
                    result.model_dump(mode="json", exclude={"error"})
                ),
            },
            error=self._redact_error(managed, result.error),
        )

    async def begin_test_write(self, request: BrowserTestWriteBeginRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        try:
            if (
                managed.environment_id is None
                or self.environment_store is None
                or self.artifact_root is None
            ):
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "test-write exploration requires a trusted environment and artifact store",
                )
            if managed.test_write_started:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "this browser session already used its test-write exploration grant",
                )
            if managed.auth_frozen or not managed.authenticated:
                raise automation_error(
                    ErrorClassification.AUTHENTICATION_REQUIRED,
                    "test-write exploration requires a verified authenticated session",
                )
            environment = self.environment_store.get(managed.environment_id)
            policy = environment.write_policy
            if policy is None:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "environment does not declare a test-write policy",
                )
            browser_capability = environment.browser_capability(
                request.capability, request.resource_kind, request.operation
            )
            if browser_capability is None:
                raise automation_error(
                    ErrorClassification.TASK_NOT_SUPPORTED_BY_BROWSER,
                    "environment has no declared browser route for this capability",
                    environment_id=managed.environment_id,
                    capability=request.capability,
                    resource_kind=request.resource_kind,
                    operation=request.operation,
                    available_contracts=[
                        {
                            "capability": item.capability,
                            "resource_kind": item.resource_kind,
                            "operation": item.operation,
                        }
                        for item in environment.browser_capabilities
                        if item.supported
                    ],
                )
            if not browser_capability.supported:
                raise automation_error(
                    ErrorClassification.TASK_NOT_SUPPORTED_BY_BROWSER,
                    "environment does not support this capability through the browser",
                    environment_id=managed.environment_id,
                    capability=request.capability,
                    resource_kind=request.resource_kind,
                    reason=browser_capability.reason,
                )
            authorization = policy.authorize(
                environment_id=managed.environment_id,
                capability=request.capability,
                operation=request.operation,
                resource_name=request.resource_name,
                authenticated=True,
                has_postcondition=True,
                allowed_setup_controls=browser_capability.allowed_setup_controls,
                allowed_submit_controls=browser_capability.allowed_submit_controls,
                demo_allow_observed_controls=browser_capability.demo_allow_observed_controls,
            )
            if not isinstance(managed.browser, ResourceLedgerBrowserAPI):
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "browser runtime does not support ResourceLedger evidence",
                )
            context = self._context(
                request,
                managed,
                workflow_id="browser.exploration.test-write",
                max_risk=self._write_risk(request.operation),
                allowed_origins=managed.authentication_origins,
            ).model_copy(update={"write_authorization": authorization})
            artifacts = ArtifactWriter(self.artifact_root, context, managed.browser.redactor)
            managed.browser.bind_resource_ledger(artifacts.write_resource_ledger)
            managed.test_write_started = True
            managed.test_write_active = True
            managed.exploration_steps = 0
            managed.write_authorization = authorization
            managed.write_resource_kind = request.resource_kind
            managed.write_idempotency_key = request.idempotency_key
            managed.write_expected_postcondition = request.expected_postcondition
            managed.artifacts = artifacts
            return ToolResult(
                status="passed",
                phase="safety",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=managed.run_id,
                data={
                    "session_id": request.session_id,
                    "environment_id": managed.environment_id,
                    "capability": request.capability,
                    "resource_kind": request.resource_kind,
                    "resource_name": request.resource_name,
                    "operation": request.operation,
                    "single_submit": True,
                    "cleanup": "manual-or-environment-reset",
                    "retention": browser_capability.retention,
                },
                artifact_directory=str(artifacts.directory),
                evidence_manifest=str(artifacts.manifest_path),
            )
        except (AutomationException, OSError, ValueError) as exc:
            error = (
                exc.error
                if isinstance(exc, AutomationException)
                else automation_error(
                    ErrorClassification.INTERNAL_ERROR,
                    "test-write exploration could not initialize its evidence",
                ).error
            )
            return ToolResult(
                status="failed",
                phase="safety",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=managed.run_id,
                error=self._redact_error(managed, error),
            )

    async def test_write_click(self, request: BrowserTestWriteClickRequest) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"button", "link", "menu_item", "clickable"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            ExploreClickAction(
                target=target,
                risk=self._managed_write_risk(managed),
                expected_revision=request.expected_revision,
            ),
        )

    async def test_write_advance(
        self, request: BrowserTestWriteAdvanceRequest
    ) -> ToolResult:
        """Advance one observed wizard control without consuming the final submit."""
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"button", "menu_item", "link", "clickable"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            AdvanceAction(
                target=target,
                risk=self._managed_write_risk(managed),
                expected_revision=request.expected_revision,
            ),
        )

    async def test_write_fill(self, request: BrowserTestWriteFillRequest) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"textbox", "richtextbox"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            FillTextAction(
                target=target,
                value=request.value,
                risk=self._managed_write_risk(managed),
                expected_revision=request.expected_revision,
            ),
        )

    async def test_write_select_radio(
        self, request: BrowserTestWriteSelectRadioRequest
    ) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"radio"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            SelectRadioAction(
                target=target,
                risk=self._managed_write_risk(managed),
                expected_revision=request.expected_revision,
            ),
        )

    async def test_write_select_combobox(
        self, request: BrowserTestWriteSelectComboboxRequest
    ) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"select"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            SelectComboboxAction(
                target=target,
                value=request.value,
                risk=self._managed_write_risk(managed),
                expected_revision=request.expected_revision,
            ),
        )

    async def test_write_submit(
        self, request: BrowserTestWriteSubmitRequest, *, demo: bool = False
    ) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        try:
            if managed is None or managed.write_authorization is None:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "test-write exploration is not active",
                )
            if demo and not managed.write_authorization.demo_allow_observed_controls:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "the environment capability does not allow demo observed-control submit",
                )
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_mutation_target(target, {"button", "clickable"})
            self._validate_write_verification(
                request.verification,
                managed.write_authorization.resource_name,
                managed.write_authorization.operation,
                managed.write_expected_postcondition,
            )
            assert managed.write_resource_kind is not None
            assert managed.write_idempotency_key is not None
            action = SubmitAction(
                target=target,
                intent=WriteIntent(
                    operation=managed.write_authorization.operation,
                    capability=managed.write_authorization.capability,
                    resource_kind=managed.write_resource_kind,
                    resource_name=managed.write_authorization.resource_name,
                    idempotency_key=managed.write_idempotency_key,
                ),
                verification=request.verification,
                risk=self._managed_write_risk(managed),
                demo=demo,
                expected_revision=request.expected_revision,
            )
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        result = await self._execute_test_write(request, action)
        if result.status == "passed":
            self._finish_test_write(managed, "passed")
        return result

    async def click(self, request: BrowserClickRequest) -> ToolResult:
        """Follow one same-origin semantic link without requiring a write grant."""
        managed = self._sessions.get(request.session_id)
        try:
            target = self._resolve_observed_test_write_target(
                managed, request.target, request.expected_revision
            )
            self._validate_navigation_target(target)
        except AutomationException as exc:
            return self._exploration_failure(request, exc.error)
        assert managed is not None
        async with managed.exploration_lock:
            try:
                self._consume_exploration_observation(managed, request.expected_revision)
            except AutomationException as exc:
                return self._exploration_failure(request, exc.error)
            return await self._execute_readonly_exploration(
                request,
                ClickAction(
                    target=target,
                    risk=RiskLevel.READONLY,
                    expected_revision=request.expected_revision,
                ),
            )

    async def scroll(self, request: BrowserScrollRequest) -> ToolResult:
        """Move one fixed viewport step after a fresh observation."""
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, ensure_trace_id(request.trace_id))
        async with managed.exploration_lock:
            try:
                self._consume_exploration_observation(managed, request.expected_revision)
            except AutomationException as exc:
                return self._exploration_failure(request, exc.error)
            return await self._execute_readonly_exploration(
                request,
                ScrollAction(
                    direction=request.direction,
                    expected_revision=request.expected_revision,
                ),
            )

    async def fill_text(self, request: BrowserFillTextRequest) -> ToolResult:
        try:
            self._validate_mutation_target(request.target, {"textbox"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            FillTextAction(
                target=request.target,
                value=request.value,
                risk=RiskLevel.TEST_WRITE,
                expected_revision=request.expected_revision,
            ),
        )

    async def select(self, request: BrowserSelectRequest) -> ToolResult:
        try:
            self._validate_mutation_target(request.target, {"select"})
        except AutomationException as exc:
            return self._test_write_preflight_failure(request, exc.error)
        return await self._execute_test_write(
            request,
            SelectAction(
                target=request.target,
                value=request.value,
                risk=RiskLevel.TEST_WRITE,
                expected_revision=request.expected_revision,
            ),
        )

    async def submit(self, request: BrowserSubmitRequest) -> ToolResult:
        # Submit keeps the existing ledger-backed intent and exact-result guard.
        return await self.test_write_submit(
            BrowserTestWriteSubmitRequest.model_validate(request.model_dump())
        )

    async def simple_fill_text(self, request: BrowserFillTextRequest) -> ToolResult:
        return await self._execute_simple_form(
            request,
            FillTextAction(
                target=request.target,
                value=request.value,
                risk=RiskLevel.READONLY,
                expected_revision=request.expected_revision,
            ),
        )

    async def simple_select(self, request: BrowserSelectRequest) -> ToolResult:
        return await self._execute_simple_form(
            request,
            SelectAction(
                target=request.target,
                value=request.value,
                risk=RiskLevel.READONLY,
                expected_revision=request.expected_revision,
            ),
        )

    async def simple_submit(self, request: BrowserSimpleSubmitRequest) -> ToolResult:
        return await self._execute_simple_form(
            request,
            SimpleSubmitAction(
                target=request.target,
                expected_revision=request.expected_revision,
            ),
        )

    async def create_metadata_table(self, request: MetadataTableCreateRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        try:
            if (
                managed.environment_id is None
                or self.environment_store is None
                or self.artifact_root is None
            ):
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "metadata table creation requires a trusted Environment",
                )
            if managed.test_write_started:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "this browser session already used its test-write grant",
                )
            if managed.auth_frozen or not managed.authenticated:
                raise automation_error(
                    ErrorClassification.AUTHENTICATION_REQUIRED,
                    "metadata table creation requires an authenticated session",
                )
            environment = self.environment_store.get(managed.environment_id)
            policy = environment.write_policy
            if policy is None:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "Environment has no write policy",
                )
            capability = "metadata.table.create"
            resource_kind = "table"
            operations = [
                item
                for item in environment.json_create_operations
                if item.capability == capability and item.resource_kind == resource_kind
            ]
            cleanup_plans = [
                item
                for item in environment.api_cleanup_plans
                if item.capability == capability and item.resource_kind == resource_kind
            ]
            if len(operations) != 1 or len(cleanup_plans) != 1:
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "metadata table creation requires trusted create and cleanup definitions",
                )
            if not isinstance(managed.browser, JsonCreateBrowserAPI):
                raise automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "browser runtime does not support controlled JSON creation",
                )
            authorization = policy.authorize(
                environment_id=managed.environment_id,
                capability=capability,
                operation="create",
                resource_name=request.table_name,
                authenticated=True,
                has_postcondition=True,
            )
            resource_locator = f"{request.database_schema}.{request.table_name}"
            context = self._context(
                request,
                managed,
                workflow_id="business.metadata.table.create",
            max_risk=self._managed_write_risk(managed),
                allowed_origins=managed.authentication_origins,
            ).model_copy(update={"write_authorization": authorization})
            artifacts = ArtifactWriter(self.artifact_root, context, managed.browser.redactor)
            managed.browser.bind_resource_ledger(artifacts.write_resource_ledger)
            managed.test_write_started = True
            managed.write_authorization = authorization
            managed.write_resource_kind = resource_kind
            managed.write_idempotency_key = request.idempotency_key
            managed.artifacts = artifacts
            payload: dict[str, object] = {
                "name": request.table_name,
                "databaseSchema": request.database_schema,
                "tableType": request.table_type,
                "columns": [
                    {
                        "name": column.name,
                        "dataType": column.data_type,
                        **(
                            {"description": column.description}
                            if column.description is not None
                            else {}
                        ),
                        **(
                            {"dataLength": column.data_length}
                            if column.data_length is not None
                            else {}
                        ),
                    }
                    for column in request.columns
                ],
                **({"description": request.description} if request.description is not None else {}),
            }
            result = await managed.browser.create_json_resource(
                operations[0],
                payload,
                request.table_name,
                resource_locator,
                request.idempotency_key,
                context,
            )
            managed.recorder.append(
                MetadataTableCreateAuditAction(
                    resource_kind=resource_kind,
                    resource_name=request.table_name,
                    database_schema=request.database_schema,
                ),
                result,
            )
            managed.revision = result.revision_after
            self._update_auth_state(managed, result)
            managed.artifact_status = "passed" if result.status == "passed" else "needs-review"
            artifacts.finalize(managed.artifact_status)
            return ToolResult(
                status=result.status,
                phase="verification",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=managed.run_id,
                data={
                    "session_id": request.session_id,
                    "resource_kind": resource_kind,
                    "resource_name": request.table_name,
                    "fully_qualified_name": resource_locator,
                    "action_result": managed.browser.redactor.redact(
                        result.model_dump(mode="json", exclude={"error"})
                    ),
                },
                error=self._redact_error(managed, result.error),
                artifact_directory=str(artifacts.directory),
                evidence_manifest=str(artifacts.manifest_path),
            )
        except (AutomationException, OSError, ValueError) as exc:
            error = (
                exc.error
                if isinstance(exc, AutomationException)
                else automation_error(
                    ErrorClassification.INTERNAL_ERROR,
                    "metadata table creation could not initialize",
                ).error
            )
            return ToolResult(
                status="failed",
                phase="safety",
                trace_id=trace_id,
                request_id=request.request_id,
                run_id=managed.run_id,
                error=self._redact_error(managed, error),
            )

    async def navigate(self, request: BrowserNavigateRequest) -> ToolResult:
        action = NavigateAction(url=request.url, expected_revision=request.expected_revision)
        return await self._execute(request, action)

    async def observe(self, request: BrowserSessionRequest) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        revision = managed.revision if managed is not None else None
        result = await self._execute(request, ObserveAction(expected_revision=revision))
        if managed is not None and result.status == "passed":
            managed.exploration_observation_ready = True
        return result

    async def assert_page(self, request: BrowserAssertRequest) -> ToolResult:
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, ensure_trace_id(request.trace_id))
        async with managed.exploration_lock:
            try:
                expected_revision = self._validate_observed_assertion(
                    managed, request.assertion, request.expected_revision
                )
                self._consume_exploration_observation(managed, expected_revision)
            except AutomationException as exc:
                return self._exploration_failure(request, exc.error)
            return await self._execute(
                request,
                AssertAction(
                    assertion=request.assertion,
                    expected_revision=expected_revision,
                ),
            )

    async def trajectory(self, request: BrowserSessionRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        return ToolResult(
            status="passed",
            phase="inspection",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "events": [item.model_dump(mode="json") for item in managed.recorder.snapshot()],
            },
        )

    async def suggest(self, request: BrowserSessionRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        observation = await managed.browser.observe()
        suggestions = self.explorer.suggest(observation)
        return ToolResult(
            status="passed",
            phase="inspection",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "revision": observation.revision,
                "suggestions": managed.browser.redactor.redact(
                    [item.model_dump(mode="json") for item in suggestions]
                ),
            },
        )

    async def close(self, request: BrowserSessionRequest) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        await self._discard(request.session_id)
        return ToolResult(
            status="passed",
            phase="cleanup",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={"session_id": request.session_id, "closed": True},
        )

    async def close_all(self) -> None:
        for session_id in tuple(self._sessions):
            await self._discard(session_id)

    async def cleanup_resource(
        self,
        request: BrowserSessionRequest,
        plan: CleanupPlan,
        record: ResourceRecord,
        cleanup_run_id: str,
    ) -> ActionResult:
        managed = self._sessions.get(request.session_id)
        if managed is None:
            raise automation_error(
                ErrorClassification.VALIDATION_ERROR,
                "browser session was not found",
                session_id=request.session_id,
            )
        if managed.environment_id != record.environment_id:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "cleanup session environment does not match the resource ledger",
            )
        if not managed.authentication_enabled or managed.auth_frozen or not managed.authenticated:
            raise automation_error(
                ErrorClassification.AUTHENTICATION_REQUIRED,
                "cleanup requires a verified authenticated, unfrozen session",
                environment_id=record.environment_id,
            )
        if not isinstance(managed.browser, CleanupBrowserAPI):
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "browser runtime does not support controlled cleanup",
            )
        result = await managed.browser.cleanup_resource(
            plan,
            record,
            self._context(
                request,
                managed,
                workflow_id="resource.cleanup.compensation",
                max_risk=RiskLevel.DELETE,
                allowed_origins=managed.authentication_origins,
            ).model_copy(update={"run_id": cleanup_run_id}),
        )
        self._update_auth_state(managed, result)
        managed.revision = result.revision_after
        managed.recorder.append(
            CleanupAuditAction(
                environment_id=record.environment_id,
                resource_kind=record.resource_kind,
            ),
            result,
        )
        return result

    async def cleanup_api_resource(
        self,
        request: BrowserSessionRequest,
        plan: ApiCleanupPlan,
        record: ResourceRecord,
        cleanup_run_id: str,
    ) -> ActionResult:
        managed = self._sessions.get(request.session_id)
        if managed is None:
            raise automation_error(
                ErrorClassification.VALIDATION_ERROR,
                "browser session was not found",
                session_id=request.session_id,
            )
        if managed.environment_id != record.environment_id:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "cleanup session environment does not match the resource ledger",
            )
        if not managed.authentication_enabled or managed.auth_frozen or not managed.authenticated:
            raise automation_error(
                ErrorClassification.AUTHENTICATION_REQUIRED,
                "API cleanup requires an authenticated, unfrozen session",
            )
        if not isinstance(managed.browser, ApiCleanupBrowserAPI):
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "browser runtime does not support controlled API cleanup",
            )
        result = await managed.browser.cleanup_api_resource(
            plan,
            record,
            self._context(
                request,
                managed,
                workflow_id="resource.cleanup.api-compensation",
                max_risk=RiskLevel.DELETE,
                allowed_origins=managed.authentication_origins,
            ).model_copy(update={"run_id": cleanup_run_id}),
        )
        self._update_auth_state(managed, result)
        managed.revision = result.revision_after
        managed.recorder.append(
            CleanupAuditAction(
                environment_id=record.environment_id,
                resource_kind=record.resource_kind,
            ),
            result,
        )
        return result

    def recording(self, session_id: str) -> tuple[str, tuple[TrajectoryEvent, ...]]:
        managed = self._sessions.get(session_id)
        if managed is None:
            raise automation_error(
                ErrorClassification.VALIDATION_ERROR,
                "browser session was not found",
                session_id=session_id,
            )
        return managed.origin, managed.recorder.snapshot()

    def recording_environment(self, session_id: str) -> str | None:
        managed = self._sessions.get(session_id)
        if managed is None:
            raise automation_error(
                ErrorClassification.VALIDATION_ERROR,
                "browser session was not found",
                session_id=session_id,
            )
        return managed.environment_id

    async def _execute(self, request: BrowserSessionRequest, action: object) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        assert isinstance(action, (NavigateAction, ObserveAction, AssertAction))
        result = await managed.browser.execute(action, self._context(request, managed))
        managed.recorder.append(action, result)
        managed.revision = result.revision_after
        self._remember_observation(managed, result)
        self._update_auth_state(managed, result)
        if result.status == "failed":
            self._finish_test_write(managed, "needs-review")
        return ToolResult(
            status=result.status,
            phase="inspection" if result.status == "passed" else "verification",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "action_result": managed.browser.redactor.redact(
                    result.model_dump(mode="json", exclude={"error"})
                ),
            },
            error=self._redact_error(managed, result.error),
        )

    async def _execute_test_write(
        self, request: BrowserSessionRequest, action: WebAction
    ) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        if (
            not managed.test_write_active
            or managed.write_authorization is None
            or managed.auth_frozen
            or not managed.authenticated
        ):
            return self._test_write_failure(
                request,
                automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "test-write exploration is not active on this authenticated session",
                ).error,
            )
        if managed.exploration_steps >= self.max_exploration_steps:
            return self._test_write_failure(
                request,
                automation_error(
                    ErrorClassification.POLICY_DENIED,
                    "exploration step budget is exhausted",
                    max_exploration_steps=self.max_exploration_steps,
                ).error,
            )
        context = self._context(
            request,
            managed,
            workflow_id="browser.exploration.test-write",
            max_risk=self._managed_write_risk(managed),
            allowed_origins=managed.authentication_origins,
        ).model_copy(update={"write_authorization": managed.write_authorization})
        result = await managed.browser.execute(action, context)
        managed.exploration_steps += 1
        managed.recorder.append(action, result)
        managed.revision = result.revision_after
        self._remember_observation(managed, result)
        self._update_auth_state(managed, result)
        return ToolResult(
            status=result.status,
            phase="verification" if action.type == "submit" else "execution",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "action_result": managed.browser.redactor.redact(
                    result.model_dump(mode="json", exclude={"error"})
                ),
                "observation": (
                    managed.browser.redactor.redact(result.observation.model_dump(mode="json"))
                    if result.observation is not None
                    else None
                ),
                "exploration_steps": managed.exploration_steps,
                "exploration_steps_remaining": self.max_exploration_steps
                - managed.exploration_steps,
            },
            error=self._redact_error(managed, result.error),
            artifact_directory=(
                str(managed.artifacts.directory) if managed.artifacts is not None else None
            ),
            evidence_manifest=(
                str(managed.artifacts.manifest_path) if managed.artifacts is not None else None
            ),
        )

    async def _execute_readonly_exploration(
        self, request: BrowserSessionRequest, action: ClickAction | ScrollAction
    ) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        if managed.auth_frozen:
            return self._exploration_failure(
                request,
                automation_error(
                    ErrorClassification.AUTHENTICATION_REQUIRED,
                    "browser session is frozen pending trusted authentication recovery",
                ).error,
            )
        if managed.exploration_steps >= self.max_exploration_steps:
            return self._exploration_failure(
                request,
                automation_error(
                    ErrorClassification.EXPLORATION_RETRY_EXHAUSTED,
                    "browser exploration step budget is exhausted",
                    max_exploration_steps=self.max_exploration_steps,
                ).error,
            )
        if managed.consecutive_exploration_failures >= self.max_exploration_failures:
            return self._exploration_failure(
                request,
                automation_error(
                    ErrorClassification.EXPLORATION_RETRY_EXHAUSTED,
                    "browser exploration retry budget is exhausted",
                    max_exploration_failures=self.max_exploration_failures,
                ).error,
            )
        result = await managed.browser.execute(
            action,
            self._context(
                request,
                managed,
                workflow_id="browser.exploration.readonly-link",
                max_risk=RiskLevel.READONLY,
                allowed_origins=managed.authentication_origins,
            ),
        )
        managed.exploration_steps += 1
        managed.recorder.append(action, result)
        managed.revision = result.revision_after
        self._remember_observation(managed, result)
        self._update_auth_state(managed, result)
        if result.status == "passed":
            managed.consecutive_exploration_failures = 0
        elif result.error is not None and result.error.classification in {
            ErrorClassification.BROWSER_ERROR,
            ErrorClassification.TARGET_NOT_FOUND,
        }:
            managed.consecutive_exploration_failures += 1
            if managed.consecutive_exploration_failures >= self.max_exploration_failures:
                return self._exploration_failure(
                    request,
                    automation_error(
                        ErrorClassification.EXPLORATION_RETRY_EXHAUSTED,
                        "browser exploration failed repeatedly",
                        last_error=result.error.classification.value,
                        attempts=managed.consecutive_exploration_failures,
                        max_exploration_failures=self.max_exploration_failures,
                    ).error,
                )
        return ToolResult(
            status=result.status,
            phase="execution" if result.status == "passed" else "verification",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "action_result": managed.browser.redactor.redact(
                    result.model_dump(mode="json", exclude={"error"})
                ),
                "observation": (
                    managed.browser.redactor.redact(result.observation.model_dump(mode="json"))
                    if result.observation is not None
                    else None
                ),
                "exploration_steps": managed.exploration_steps,
                "exploration_steps_remaining": self.max_exploration_steps
                - managed.exploration_steps,
                "retry_attempts": managed.consecutive_exploration_failures,
                "retry_attempts_remaining": self.max_exploration_failures
                - managed.consecutive_exploration_failures,
            },
            error=self._redact_error(managed, result.error),
        )

    async def _execute_simple_form(
        self,
        request: BrowserSessionRequest,
        action: FillTextAction | SelectAction | SimpleSubmitAction,
    ) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is None:
            return self._not_found(request, trace_id)
        if managed.environment_id is not None or not self._is_loopback_url(managed.origin):
            return self._exploration_failure(
                request,
                automation_error(
                    ErrorClassification.ORIGIN_NOT_ALLOWED,
                    "simple form actions require a loopback session without an environment",
                ).error,
            )
        result = await managed.browser.execute(
            action,
            self._context(
                request,
                managed,
                workflow_id="browser.simple.form",
                max_risk=RiskLevel.READONLY,
            ).model_copy(update={"allow_local_form_actions": True}),
        )
        managed.recorder.append(action, result)
        managed.revision = result.revision_after
        self._remember_observation(managed, result)
        return ToolResult(
            status=result.status,
            phase="execution",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id,
            data={
                "session_id": request.session_id,
                "action_result": managed.browser.redactor.redact(
                    result.model_dump(mode="json", exclude={"error"})
                ),
                "observation": (
                    managed.browser.redactor.redact(result.observation.model_dump(mode="json"))
                    if result.observation is not None
                    else None
                ),
            },
            error=self._redact_error(managed, result.error),
        )

    def _test_write_failure(self, request: BrowserSessionRequest, error: ErrorDetail) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        if managed is not None and managed.test_write_active:
            self._finish_test_write(managed, "needs-review")
        return ToolResult(
            status="failed",
            phase="safety",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id if managed is not None else None,
            error=(self._redact_error(managed, error) if managed is not None else error),
        )

    def _test_write_preflight_failure(
        self, request: BrowserSessionRequest, error: ErrorDetail
    ) -> ToolResult:
        """Return a no-side-effect validation error without consuming a write grant."""
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        return ToolResult(
            status="failed",
            phase="safety",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id if managed is not None else None,
            error=(self._redact_error(managed, error) if managed is not None else error),
        )

    def _exploration_failure(
        self, request: BrowserSessionRequest, error: ErrorDetail
    ) -> ToolResult:
        trace_id = ensure_trace_id(request.trace_id)
        managed = self._sessions.get(request.session_id)
        return ToolResult(
            status="failed",
            phase="execution",
            trace_id=trace_id,
            request_id=request.request_id,
            run_id=managed.run_id if managed is not None else None,
            error=(self._redact_error(managed, error) if managed is not None else error),
        )

    @staticmethod
    def _validate_mutation_target(target: TargetSpec, expected_controls: set[str]) -> None:
        if target.expected_control not in expected_controls:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "test-write target must declare an allowed control type",
            )
        if any(item.kind in {"css", "text"} for item in target.strategies):
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "test-write exploration requires semantic target strategies",
            )

    @staticmethod
    def _remember_observation(managed: ManagedBrowserSession, result: ActionResult) -> None:
        if result.observation is not None:
            managed.latest_observation = result.observation

    @staticmethod
    def _consume_exploration_observation(
        managed: ManagedBrowserSession, expected_revision: int
    ) -> None:
        observation = managed.latest_observation
        if observation is None or not managed.exploration_observation_ready:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "exploration requires a fresh browser_observe before each action",
            )
        if observation.revision != expected_revision:
            raise automation_error(
                ErrorClassification.STALE_REFERENCE,
                "exploration action was not selected from the current page revision",
                expected=expected_revision,
                observed=observation.revision,
            )
        managed.exploration_observation_ready = False

    @classmethod
    def _validate_observed_exploration_target(
        cls,
        managed: ManagedBrowserSession | None,
        target: TargetSpec,
        expected_revision: int,
    ) -> None:
        cls._validate_observed_test_write_target(managed, target, expected_revision)

    @classmethod
    def _validate_observed_assertion(
        cls,
        managed: ManagedBrowserSession,
        assertion: Assertion,
        expected_revision: int | None,
    ) -> int:
        observation = managed.latest_observation
        if observation is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "page assertions require a fresh browser_observe",
            )
        revision = observation.revision if expected_revision is None else expected_revision
        if assertion.type == "target_visible":
            assert assertion.target is not None
            cls._validate_observed_test_write_target(managed, assertion.target, revision)
        elif assertion.type == "target_not_visible":
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "negative target assertions cannot be used to probe undisclosed controls",
            )
        elif assertion.type == "text_visible":
            assert assertion.value is not None
            if assertion.value not in observation.text_excerpt:
                raise automation_error(
                    ErrorClassification.TARGET_NOT_FOUND,
                    "text assertion is not present in the latest page observation",
                    revision=observation.revision,
                )
        return revision

    @staticmethod
    def _finish_test_write(managed: ManagedBrowserSession, status: EvidenceStatus) -> None:
        managed.test_write_active = False
        if managed.artifacts is not None and managed.artifact_status == "running":
            managed.artifact_status = status
            managed.artifacts.finalize(status)

    @staticmethod
    def _resolve_observed_test_write_target(
        managed: ManagedBrowserSession | None,
        target: TargetSpec,
        expected_revision: int,
    ) -> TargetSpec:
        if managed is None or managed.latest_observation is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "test-write target requires a current page observation",
            )
        observation = managed.latest_observation
        if observation.revision != expected_revision:
            raise automation_error(
                ErrorClassification.STALE_REFERENCE,
                "test-write target was not selected from the current page revision",
                expected=expected_revision,
                observed=observation.revision,
            )
        if len(target.strategies) != 1 or target.strategies[0].kind not in {"role", "testid"}:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "test-write target must use one observed role/name or test id",
            )
        strategy = target.strategies[0]
        if strategy.kind == "role" and strategy.name is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "test-write target must include an observed accessible name",
            )
        for control in observation.interactive_controls:
            matches_role = (
                control.region == target.region
                and control.role == strategy.role
                and control.accessible_name == strategy.name
                and (
                    target.expected_control is None
                    or control.expected_control == target.expected_control
                )
                and control.match_count == 1
            )
            matches_test_id = (
                control.region == target.region
                and control.test_id == strategy.value
                and (
                    target.expected_control is None
                    or control.expected_control == target.expected_control
                )
                and control.match_count == 1
            )
            if matches_role if strategy.kind == "role" else matches_test_id:
                return target.model_copy(
                    update={"expected_control": control.expected_control}
                )
        raise automation_error(
            ErrorClassification.TARGET_NOT_FOUND,
            "test-write target is not a unique control in the latest page observation",
            revision=observation.revision,
        )

    @classmethod
    def _validate_observed_test_write_target(
        cls,
        managed: ManagedBrowserSession | None,
        target: TargetSpec,
        expected_revision: int,
    ) -> None:
        cls._resolve_observed_test_write_target(managed, target, expected_revision)

    @staticmethod
    def _validate_navigation_target(target: TargetSpec) -> None:
        if target.expected_control != "link":
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "readonly exploration click must declare expected_control=link",
            )
        if any(item.kind in {"css", "text"} for item in target.strategies):
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "readonly exploration requires semantic target strategies",
            )

    @classmethod
    def _validate_write_verification(
        cls,
        assertion: Assertion,
        resource_name: str,
        operation: Literal["create", "update", "delete"] = "create",
        expected_postcondition: str | None = None,
    ) -> None:
        if operation == "delete":
            if assertion.type == "target_not_visible" and assertion.target is not None and any(
                item.name == resource_name or item.value == resource_name
                for item in assertion.target.strategies
            ):
                return
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "delete verification must prove the bound resource is absent",
            )
        expected_value = resource_name if operation == "create" else expected_postcondition
        if expected_value is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "update writes require a bound expected postcondition",
            )
        if assertion.type == "text_visible" and assertion.value == expected_value:
            return
        if assertion.type == "target_visible" and assertion.target is not None:
            cls._validate_mutation_target(
                assertion.target,
                {"link", "heading", "row", "button"},
            )
            if any(
                item.name == expected_value or item.value == expected_value
                for item in assertion.target.strategies
            ):
                return
        raise automation_error(
            ErrorClassification.POLICY_DENIED,
            "write verification must prove the bound postcondition is visible",
        )

    @staticmethod
    def _write_risk(operation: Literal["create", "update", "delete"]) -> RiskLevel:
        return RiskLevel.DELETE if operation == "delete" else RiskLevel.TEST_WRITE

    @classmethod
    def _managed_write_risk(cls, managed: ManagedBrowserSession | None) -> RiskLevel:
        if managed is None or managed.write_authorization is None:
            return RiskLevel.TEST_WRITE
        return cls._write_risk(managed.write_authorization.operation)

    def _context(
        self,
        request: BrowserSessionRequest | BrowserSessionStartRequest,
        managed: ManagedBrowserSession,
        workflow_id: str = "browser.exploration.readonly",
        max_risk: RiskLevel = RiskLevel.READONLY,
        allowed_origins: tuple[str, ...] | None = None,
    ) -> RunContext:
        return RunContext(
            trace_id=ensure_trace_id(request.trace_id),
            request_id=request.request_id,
            run_id=managed.run_id,
            workflow_id=workflow_id,
            allowed_origins=allowed_origins or (managed.origin,),
            max_risk=max_risk,
            action_timeout_ms=self.action_timeout_ms,
            navigation_timeout_ms=self.navigation_timeout_ms,
        )

    @staticmethod
    def _is_loopback_url(url: str) -> bool:
        try:
            return urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
        except ValueError:
            return False

    def _authentication_for(
        self, request: BrowserSessionStartRequest
    ) -> BrowserAuthenticationDefinition | None:
        if request.environment_id is None:
            return None
        if self.environment_store is None or self.authenticated_browser_factory is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "trusted authentication configuration is unavailable",
                environment_id=request.environment_id,
            )
        environment = self.environment_store.get(request.environment_id)
        authentication = environment.authentication
        if authentication is None:
            raise automation_error(
                ErrorClassification.POLICY_DENIED,
                "environment does not permit browser authentication recovery",
                environment_id=request.environment_id,
            )
        if normalized_origin(request.url) != authentication.origin:
            raise automation_error(
                ErrorClassification.ORIGIN_NOT_ALLOWED,
                "browser session URL does not match the trusted authentication origin",
                environment_id=request.environment_id,
                origin=normalized_origin(request.url),
            )
        return authentication

    @staticmethod
    def _redact_error(
        managed: ManagedBrowserSession, error: ErrorDetail | None
    ) -> ErrorDetail | None:
        if error is None:
            return None
        return ErrorDetail.model_validate(
            managed.browser.redactor.redact(error.model_dump(mode="json"))
        )

    @staticmethod
    def _update_auth_state(managed: ManagedBrowserSession, result: BaseModel) -> None:
        observation = getattr(result, "observation", None)
        if observation is not None:
            managed.auth_frozen = bool(observation.auth_frozen)
            managed.authenticated = (
                observation.auth_state == "authenticated" and not managed.auth_frozen
            )
            return
        error = getattr(result, "error", None)
        if (
            error is not None
            and error.classification == ErrorClassification.AUTHENTICATION_REQUIRED
        ):
            managed.auth_frozen = True

    async def _discard(self, session_id: str) -> None:
        managed = self._sessions.pop(session_id, None)
        if managed is not None:
            async with managed.auth_lock:
                try:
                    if managed.transient_secrets is not None:
                        managed.transient_secrets.clear()
                    if managed.artifacts is not None:
                        final_status = (
                            "needs-review"
                            if managed.artifact_status == "running"
                            else managed.artifact_status
                        )
                        managed.artifacts.finalize(final_status)
                    await managed.browser.close()
                finally:
                    managed.browser.redactor.clear_sensitive_values()

    def _not_found(self, request: BrowserSessionRequest, trace_id: str) -> ToolResult:
        return self._failure(
            request,
            trace_id,
            ErrorClassification.VALIDATION_ERROR,
            "browser session was not found",
            session_id=request.session_id,
        )

    @staticmethod
    def _failure(
        request: BrowserSessionRequest | BrowserSessionStartRequest,
        trace_id: str,
        classification: ErrorClassification,
        message: str,
        **details: object,
    ) -> ToolResult:
        return ToolResult(
            status="failed",
            phase="validation",
            trace_id=trace_id,
            request_id=request.request_id,
            error=automation_error(classification, message, **details).error,
        )


def register_browser_tools(mcp: FastMCP, service: BrowserSessionService) -> None:
    @mcp.tool()
    async def browser_session_start(request: BrowserSessionStartRequest) -> ToolResult:
        """Start a bounded browser session; auth requires a trusted environment binding."""
        return await service.start(request)

    @mcp.tool()
    async def browser_auth_prepare(request: BrowserAuthPrepareRequest) -> ToolResult:
        """Prepare single-use prompt credentials for one trusted frozen session."""
        return await service.prepare_authentication(request)

    @mcp.tool()
    async def browser_auth_recover(request: BrowserAuthRecoverRequest) -> ToolResult:
        """Explicitly recover one frozen session using its trusted environment policy."""
        return await service.recover_authentication(request)

    @mcp.tool()
    async def browser_test_write_begin(
        request: BrowserTestWriteBeginRequest,
    ) -> ToolResult:
        """Bind one authenticated session to one prefixed test Create intent."""
        return await service.begin_test_write(request)

    @mcp.tool()
    async def browser_click(request: BrowserClickRequest) -> ToolResult:
        """Follow one same-origin semantic link without a test-write grant."""
        return await service.click(request)

    @mcp.tool()
    async def browser_fill_text(request: BrowserFillTextRequest) -> ToolResult:
        """Explore one ordinary text input after browser_test_write_begin."""
        return await service.fill_text(request)

    @mcp.tool()
    async def browser_select(request: BrowserSelectRequest) -> ToolResult:
        """Explore one native select after browser_test_write_begin."""
        return await service.select(request)

    @mcp.tool()
    async def browser_submit(request: BrowserSubmitRequest) -> ToolResult:
        """Submit the active test-write intent once and verify its result."""
        return await service.submit(request)

    @mcp.tool()
    async def browser_test_write_click(
        request: BrowserTestWriteClickRequest,
    ) -> ToolResult:
        """Click one semantic, allowlisted setup/navigation control."""
        return await service.test_write_click(request)

    @mcp.tool()
    async def browser_test_write_fill_text(
        request: BrowserTestWriteFillRequest,
    ) -> ToolResult:
        """Fill one semantic non-secret text control in the active test-write grant."""
        return await service.test_write_fill(request)

    @mcp.tool()
    async def browser_test_write_select_radio(
        request: BrowserTestWriteSelectRadioRequest,
    ) -> ToolResult:
        """Select one observed radio option in the active test-write grant."""
        return await service.test_write_select_radio(request)

    @mcp.tool()
    async def browser_test_write_select_combobox(
        request: BrowserTestWriteSelectComboboxRequest,
    ) -> ToolResult:
        """Choose one observed option from an ARIA combobox in the active grant."""
        return await service.test_write_select_combobox(request)

    @mcp.tool()
    async def browser_test_write_submit(
        request: BrowserTestWriteSubmitRequest,
    ) -> ToolResult:
        """Submit once and verify the exact recorded test resource is visible."""
        return await service.test_write_submit(request)

    @mcp.tool()
    async def browser_navigate(request: BrowserNavigateRequest) -> ToolResult:
        """Navigate within the origin fixed when the readonly session started."""
        return await service.navigate(request)

    @mcp.tool()
    async def browser_observe(request: BrowserSessionRequest) -> ToolResult:
        """Observe the current page without changing it."""
        return await service.observe(request)

    @mcp.tool()
    async def browser_scroll(request: BrowserScrollRequest) -> ToolResult:
        """Move the viewport by one fixed, observation-bound step."""
        return await service.scroll(request)

    @mcp.tool()
    async def browser_assert(request: BrowserAssertRequest) -> ToolResult:
        """Run one readonly assertion against the current page."""
        return await service.assert_page(request)

    @mcp.tool()
    async def browser_trajectory(request: BrowserSessionRequest) -> ToolResult:
        """Return the factual, redacted trajectory recorded for a browser session."""
        return await service.trajectory(request)

    @mcp.tool()
    async def browser_suggest(request: BrowserSessionRequest) -> ToolResult:
        """Return bounded readonly Explorer suggestions from current page facts."""
        return await service.suggest(request)

    @mcp.tool()
    async def browser_session_close(request: BrowserSessionRequest) -> ToolResult:
        """Close a readonly browser session and release its resources."""
        return await service.close(request)

    _ = browser_session_start, browser_auth_prepare, browser_auth_recover
    _ = browser_test_write_begin, browser_test_write_click
    _ = browser_click, browser_fill_text, browser_select, browser_submit
    _ = (
        browser_test_write_fill_text,
        browser_test_write_select_radio,
        browser_test_write_select_combobox,
        browser_test_write_submit,
    )
    _ = browser_navigate
    _ = browser_observe, browser_scroll, browser_assert
    _ = browser_trajectory, browser_suggest, browser_session_close


def register_exploration_tools(mcp: FastMCP, service: BrowserSessionService) -> None:
    """Register only the stateful, single-step browser exploration surface."""

    @mcp.tool()
    async def browser_session_start(request: BrowserSessionStartRequest) -> ToolResult:
        """Start a bounded browser session for a trusted environment."""
        return await service.start(request)

    @mcp.tool()
    async def browser_auth_prepare(request: BrowserAuthPrepareRequest) -> ToolResult:
        """Prepare one trusted authentication recovery attempt."""
        return await service.prepare_authentication(request)

    @mcp.tool()
    async def browser_auth_recover(request: BrowserAuthRecoverRequest) -> ToolResult:
        """Recover authentication using the fixed environment policy."""
        return await service.recover_authentication(request)

    @mcp.tool()
    async def browser_test_write_begin(
        request: BrowserTestWriteBeginRequest,
    ) -> ToolResult:
        """Grant one bounded test-write exploration intent."""
        return await service.begin_test_write(request)

    @mcp.tool()
    async def browser_navigate(request: BrowserNavigateRequest) -> ToolResult:
        """Navigate within the session's trusted origin."""
        return await service.navigate(request)

    @mcp.tool()
    async def browser_observe(request: BrowserSessionRequest) -> ToolResult:
        """Return current page facts and revision."""
        return await service.observe(request)

    @mcp.tool()
    async def browser_scroll(request: BrowserScrollRequest) -> ToolResult:
        """Move the viewport by one fixed, observation-bound step."""
        return await service.scroll(request)

    @mcp.tool()
    async def browser_click(request: BrowserClickRequest) -> ToolResult:
        """Follow one guarded same-origin semantic link."""
        return await service.click(request)

    @mcp.tool()
    async def browser_fill_text(request: BrowserFillTextRequest) -> ToolResult:
        """Fill one guarded ordinary text input."""
        return await service.fill_text(request)

    @mcp.tool()
    async def browser_select(request: BrowserSelectRequest) -> ToolResult:
        """Select one value in a guarded native select."""
        return await service.select(request)

    @mcp.tool()
    async def browser_submit(request: BrowserSubmitRequest) -> ToolResult:
        """Submit the single authorized test-write intent."""
        return await service.submit(request)

    @mcp.tool()
    async def browser_assert(request: BrowserAssertRequest) -> ToolResult:
        """Assert one page fact using the current session."""
        return await service.assert_page(request)

    @mcp.tool()
    async def browser_trajectory(request: BrowserSessionRequest) -> ToolResult:
        """Return the redacted factual trajectory for this session."""
        return await service.trajectory(request)

    @mcp.tool()
    async def browser_session_close(request: BrowserSessionRequest) -> ToolResult:
        """Close the exploration session."""
        return await service.close(request)

    _ = (
        browser_session_start,
        browser_auth_prepare,
        browser_auth_recover,
        browser_test_write_begin,
        browser_navigate,
        browser_observe,
        browser_scroll,
        browser_click,
        browser_fill_text,
        browser_select,
        browser_submit,
        browser_assert,
        browser_trajectory,
        browser_session_close,
    )


def register_minimal_browser_tools(mcp: FastMCP, service: BrowserSessionService) -> None:
    """Register the smallest browser-only task surface.

    This profile omits operations and publishing capabilities. Its bounded
    test-write tools remain available for environment-declared browser routes.
    """

    @mcp.tool()
    async def browser_session_start(request: BrowserSessionStartRequest) -> ToolResult:
        """Start one browser session bound to a declared environment."""
        return await service.start(request)

    @mcp.tool()
    async def browser_auth_prepare(request: BrowserAuthPrepareRequest) -> ToolResult:
        """Prepare user-supplied credentials for one frozen trusted session."""
        return await service.prepare_authentication(request)

    @mcp.tool()
    async def browser_auth_recover(request: BrowserAuthRecoverRequest) -> ToolResult:
        """Run the environment's fixed browser authentication recovery flow."""
        return await service.recover_authentication(request)

    @mcp.tool()
    async def browser_test_write_begin(request: BrowserTestWriteBeginRequest) -> ToolResult:
        """Authorize one environment-declared, authenticated browser test write."""
        return await service.begin_test_write(request)

    @mcp.tool()
    async def browser_test_write_click(request: BrowserTestWriteClickRequest) -> ToolResult:
        """Click one semantic control while a bounded test write is active."""
        return await service.test_write_click(request)

    @mcp.tool()
    async def browser_test_write_fill_text(request: BrowserTestWriteFillRequest) -> ToolResult:
        """Fill one ordinary text field while a bounded test write is active."""
        return await service.test_write_fill(request)

    @mcp.tool()
    async def browser_test_write_select_radio(
        request: BrowserTestWriteSelectRadioRequest,
    ) -> ToolResult:
        """Select one observed radio option while a bounded test write is active."""
        return await service.test_write_select_radio(request)

    @mcp.tool()
    async def browser_test_write_select_combobox(
        request: BrowserTestWriteSelectComboboxRequest,
    ) -> ToolResult:
        """Choose one observed option from an ARIA combobox."""
        return await service.test_write_select_combobox(request)

    @mcp.tool()
    async def browser_test_write_submit(request: BrowserTestWriteSubmitRequest) -> ToolResult:
        """Submit the one authorized test write and verify its page postcondition."""
        return await service.test_write_submit(request)

    @mcp.tool()
    async def browser_navigate(request: BrowserNavigateRequest) -> ToolResult:
        """Navigate inside the browser session's trusted origin."""
        return await service.navigate(request)

    @mcp.tool()
    async def browser_observe(request: BrowserSessionRequest) -> ToolResult:
        """Return the current page facts and revision."""
        return await service.observe(request)

    @mcp.tool()
    async def browser_scroll(request: BrowserScrollRequest) -> ToolResult:
        """Move the viewport by one fixed, observation-bound step."""
        return await service.scroll(request)

    @mcp.tool()
    async def browser_click(request: BrowserClickRequest) -> ToolResult:
        """Follow one same-origin semantic link from the current page."""
        return await service.click(request)

    @mcp.tool()
    async def browser_assert(request: BrowserAssertRequest) -> ToolResult:
        """Check one readonly page fact."""
        return await service.assert_page(request)

    @mcp.tool()
    async def browser_session_close(request: BrowserSessionRequest) -> ToolResult:
        """Close the browser session."""
        return await service.close(request)

    _ = (
        browser_session_start,
        browser_auth_prepare,
        browser_auth_recover,
        browser_test_write_begin,
        browser_test_write_click,
        browser_test_write_fill_text,
        browser_test_write_select_radio,
        browser_test_write_select_combobox,
        browser_test_write_submit,
        browser_navigate,
        browser_observe,
        browser_scroll,
        browser_click,
        browser_assert,
        browser_session_close,
    )


def register_demo_browser_tools(mcp: FastMCP, service: BrowserSessionService) -> None:
    """Register the local-demo surface with repeatable wizard progression."""

    register_minimal_browser_tools(mcp, service)

    @mcp.tool()
    async def browser_demo_advance(request: BrowserTestWriteAdvanceRequest) -> ToolResult:
        """Click one observed wizard button, including an intermediate submit button."""
        return await service.test_write_advance(request)

    @mcp.tool()
    async def browser_demo_submit(request: BrowserTestWriteSubmitRequest) -> ToolResult:
        """Submit one observed final demo control with Ledger and page verification."""
        return await service.test_write_submit(request, demo=True)

    _ = browser_demo_advance, browser_demo_submit


def register_simple_browser_tools(mcp: FastMCP, service: BrowserSessionService) -> None:
    """Register direct loopback-page controls with no environment dependencies."""

    @mcp.tool()
    async def browser_start(request: BrowserSessionStartRequest) -> ToolResult:
        """Start a browser on a localhost test page."""
        return await service.start_simple(request)

    @mcp.tool()
    async def browser_observe(request: BrowserSessionRequest) -> ToolResult:
        """Observe the current local test page."""
        return await service.observe(request)

    @mcp.tool()
    async def browser_scroll(request: BrowserScrollRequest) -> ToolResult:
        """Move the viewport by one fixed, observation-bound step."""
        return await service.scroll(request)

    @mcp.tool()
    async def browser_click(request: BrowserClickRequest) -> ToolResult:
        """Follow a same-origin semantic link on the local test page."""
        return await service.click(request)

    @mcp.tool()
    async def browser_fill(request: BrowserFillTextRequest) -> ToolResult:
        """Fill one ordinary text field on the local test page."""
        return await service.simple_fill_text(request)

    @mcp.tool()
    async def browser_select(request: BrowserSelectRequest) -> ToolResult:
        """Select one native option on the local test page."""
        return await service.simple_select(request)

    @mcp.tool()
    async def browser_submit(request: BrowserSimpleSubmitRequest) -> ToolResult:
        """Submit one local test-page form."""
        return await service.simple_submit(request)

    @mcp.tool()
    async def browser_assert(request: BrowserAssertRequest) -> ToolResult:
        """Assert one fact on the local test page."""
        return await service.assert_page(request)

    @mcp.tool()
    async def browser_close(request: BrowserSessionRequest) -> ToolResult:
        """Close the local browser session."""
        return await service.close(request)

    _ = (
        browser_start,
        browser_observe,
        browser_scroll,
        browser_click,
        browser_fill,
        browser_select,
        browser_submit,
        browser_assert,
        browser_close,
    )
