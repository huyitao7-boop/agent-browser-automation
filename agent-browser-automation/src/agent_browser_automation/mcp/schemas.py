from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from agent_browser_automation.cleanup_learning.models import CleanupDraft
from agent_browser_automation.shared.errors import ErrorDetail
from agent_browser_automation.shared.tracing import TRACE_ID_PATTERN
from agent_browser_automation.testing.models import TestCase
from agent_browser_automation.workflow.action import Assertion, TargetSpec
from agent_browser_automation.workflow.types import WorkflowDefinition


class RequestContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(min_length=1, max_length=128)
    trace_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=TRACE_ID_PATTERN.pattern
    )


class DiscoveryRequest(RequestContext):
    pass


class WorkflowSearchRequest(RequestContext):
    capability: str | None = Field(default=None, min_length=1, max_length=256)
    origin: str | None = None


class BrowserSessionStartRequest(RequestContext):
    url: str
    environment_id: str | None = Field(default=None, min_length=1, max_length=128)


class BrowserSessionRequest(RequestContext):
    session_id: str = Field(min_length=1, max_length=128)


class BrowserAuthRecoverRequest(BrowserSessionRequest):
    pass


class BrowserAuthPrepareRequest(BrowserSessionRequest):
    identifier: SecretStr = Field(min_length=4, max_length=4096)
    password: SecretStr = Field(min_length=4, max_length=4096)


class BrowserNavigateRequest(BrowserSessionRequest):
    url: str
    expected_revision: int | None = Field(default=None, ge=0)


class BrowserScrollRequest(BrowserSessionRequest):
    direction: Literal["up", "down"]
    expected_revision: int = Field(ge=0)


class BrowserAssertRequest(BrowserSessionRequest):
    assertion: Assertion
    expected_revision: int | None = Field(default=None, ge=0)


class BrowserTestWriteBeginRequest(BrowserSessionRequest):
    capability: str = Field(min_length=1, max_length=256)
    resource_kind: str = Field(min_length=1, max_length=128)
    resource_name: str = Field(min_length=1, max_length=256)
    idempotency_key: str = Field(min_length=8, max_length=256)
    operation: Literal["create", "update", "delete"] = "create"
    expected_postcondition: str | None = Field(default=None, min_length=1, max_length=10_000)

    @model_validator(mode="after")
    def require_update_postcondition(self) -> "BrowserTestWriteBeginRequest":
        if self.operation in {"update", "delete"} and self.expected_postcondition is None:
            raise ValueError("update and delete test writes require expected_postcondition")
        return self


class BrowserTestWriteClickRequest(BrowserSessionRequest):
    target: TargetSpec
    expected_revision: int = Field(ge=0)


class BrowserTestWriteAdvanceRequest(BrowserSessionRequest):
    target: TargetSpec
    expected_revision: int = Field(ge=0)


class BrowserTestWriteFillRequest(BrowserSessionRequest):
    target: TargetSpec
    value: str = Field(max_length=10_000)
    expected_revision: int = Field(ge=0)


class BrowserTestWriteSelectRadioRequest(BrowserSessionRequest):
    target: TargetSpec
    expected_revision: int = Field(ge=0)


class BrowserTestWriteSelectComboboxRequest(BrowserSessionRequest):
    target: TargetSpec
    value: str = Field(min_length=1, max_length=10_000)
    expected_revision: int = Field(ge=0)


class BrowserTestWriteSubmitRequest(BrowserSessionRequest):
    target: TargetSpec
    verification: Assertion
    expected_revision: int = Field(ge=0)


# Public exploration primitives.  They are intentionally separate from the
# business-level workflow_run tool and retain the same session/revision guards.
class BrowserClickRequest(BrowserSessionRequest):
    target: TargetSpec
    expected_revision: int = Field(ge=0)


class BrowserFillTextRequest(BrowserSessionRequest):
    target: TargetSpec
    value: str = Field(max_length=10_000)
    expected_revision: int = Field(ge=0)


class BrowserSelectRequest(BrowserSessionRequest):
    target: TargetSpec
    value: str = Field(min_length=1, max_length=10_000)
    expected_revision: int = Field(ge=0)


class BrowserSubmitRequest(BrowserSessionRequest):
    target: TargetSpec
    verification: Assertion
    expected_revision: int = Field(ge=0)


class BrowserSimpleSubmitRequest(BrowserSessionRequest):
    target: TargetSpec
    expected_revision: int = Field(ge=0)


class MetadataTableColumn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")
    data_type: Literal[
        "BIGINT",
        "BOOLEAN",
        "DATE",
        "DATETIME",
        "DECIMAL",
        "DOUBLE",
        "FLOAT",
        "INT",
        "JSON",
        "SMALLINT",
        "STRING",
        "TEXT",
        "TIME",
        "TIMESTAMP",
        "VARCHAR",
    ]
    description: str | None = Field(default=None, max_length=4000)
    data_length: int | None = Field(default=None, ge=1, le=1_000_000)


class MetadataTableCreateRequest(BrowserSessionRequest):
    database_schema: str = Field(min_length=1, max_length=1024)
    table_name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,255}$")
    columns: tuple[MetadataTableColumn, ...] = Field(min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=10_000)
    table_type: Literal[
        "External",
        "Iceberg",
        "MaterializedView",
        "Regular",
        "SecureView",
        "View",
    ] = "Regular"
    idempotency_key: str = Field(min_length=8, max_length=256)

    @model_validator(mode="after")
    def unique_columns(self) -> "MetadataTableCreateRequest":
        names = [item.name for item in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("table column names must be unique")
        return self


class RunEvidenceRequest(RequestContext):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")


class ResourceLedgerPendingRequest(RequestContext):
    limit: int = Field(default=100, ge=1, le=200)


class ResourceCleanupRequest(RequestContext):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    idempotency_key: str = Field(min_length=8, max_length=256)
    session_id: str = Field(min_length=1, max_length=128)


class CleanupDraftRequest(RequestContext):
    creator_id: str = Field(min_length=1, max_length=128)
    draft: CleanupDraft


class CleanupGenerateRequest(RequestContext):
    session_id: str = Field(min_length=1, max_length=128)
    environment_id: str = Field(min_length=1, max_length=128)
    plan_id: str = Field(min_length=1, max_length=256)
    capability: str = Field(min_length=1, max_length=256)
    resource_kind: str = Field(min_length=1, max_length=128)
    resource_name: str = Field(min_length=1, max_length=256)
    resource_url: str
    identity_target: TargetSpec
    delete_target: TargetSpec
    confirmation_target: TargetSpec | None = None
    confirmation_submit_target: TargetSpec | None = None
    absence_url: str
    absence_target: TargetSpec
    creator_id: str = Field(min_length=1, max_length=128)


class CleanupDraftIdRequest(RequestContext):
    environment_id: str = Field(min_length=1, max_length=128)
    plan_id: str = Field(min_length=1, max_length=256)


class CleanupVerificationCycle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    idempotency_key: str = Field(min_length=8, max_length=256)
    session_id: str = Field(min_length=1, max_length=128)


class CleanupVerifyRequest(CleanupDraftIdRequest):
    cycles: tuple[CleanupVerificationCycle, CleanupVerificationCycle]


class CleanupReviewRequest(CleanupDraftIdRequest):
    draft_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewer_id: str = Field(min_length=1, max_length=128)
    approved: bool
    summary: str = Field(min_length=1, max_length=4000)


class TestCaseRequest(RequestContext):
    testcase: TestCase


class WorkflowDraftRequest(RequestContext):
    creator_id: str = Field(min_length=1, max_length=128)
    workflow: WorkflowDefinition


class WorkflowGenerateRequest(RequestContext):
    session_id: str = Field(min_length=1, max_length=128)
    workflow_id: str = Field(min_length=1, max_length=256)
    capability: str = Field(min_length=1, max_length=256)
    creator_id: str = Field(min_length=1, max_length=128)
    input_schema: dict[str, object] = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
    )


class WorkflowDraftIdRequest(RequestContext):
    workflow_id: str = Field(min_length=1, max_length=256)


class WorkflowVerifyRequest(WorkflowDraftIdRequest):
    inputs: dict[str, Any] = Field(default_factory=dict)


class WorkflowReviewRequest(WorkflowDraftIdRequest):
    draft_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewer_id: str = Field(min_length=1, max_length=128)
    approved: bool
    summary: str = Field(min_length=1, max_length=4000)


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: str | None = None
    capability: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    request_id: str
    trace_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=TRACE_ID_PATTERN.pattern,
    )

    @model_validator(mode="after")
    def require_selector(self) -> "WorkflowRunRequest":
        if self.workflow_id is None and self.capability is None:
            raise ValueError("workflow_id or capability is required")
        return self


class EnvironmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    environment_id: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)
    trace_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=TRACE_ID_PATTERN.pattern,
    )


class EnvironmentLogsRequest(EnvironmentRequest):
    service_id: str | None = Field(default=None, min_length=1, max_length=128)
    tail_lines: int = Field(default=200, ge=1, le=1000)


class EnvironmentRestartRequest(EnvironmentRequest):
    service_ids: tuple[str, ...] | None = None

    @model_validator(mode="after")
    def validate_service_ids(self) -> "EnvironmentRestartRequest":
        if self.service_ids is not None:
            if not self.service_ids:
                raise ValueError("service_ids must not be empty")
            if len(self.service_ids) != len(set(self.service_ids)):
                raise ValueError("service_ids must be unique")
        return self


class NextAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str
    message: str
    choices: list[dict[str, Any]] = Field(default_factory=lambda: [])


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["passed", "failed", "needs-input", "needs-review"]
    phase: Literal[
        "validation",
        "matching",
        "safety",
        "authentication",
        "inspection",
        "startup",
        "healthcheck",
        "recovery",
        "compilation",
        "diagnosis",
        "publishing",
        "execution",
        "verification",
        "cleanup",
    ]
    trace_id: str
    request_id: str
    run_id: str | None = None
    data: dict[str, Any] | None = None
    error: ErrorDetail | None = None
    next_action: NextAction | None = None
    artifact_directory: str | None = None
    evidence_manifest: str | None = None
