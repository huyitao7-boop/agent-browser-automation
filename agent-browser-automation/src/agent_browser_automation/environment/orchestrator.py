import asyncio
from collections import defaultdict
from collections.abc import Iterable

from agent_browser_automation.shared.classifications import ErrorClassification
from agent_browser_automation.shared.errors import automation_error

from .health import HealthChecker
from .models import EnvironmentDefinition, EnvironmentStatus, ServiceDefinition, ServiceStatus
from .runtime import ServiceRuntime
from .store import EnvironmentStore


class EnvironmentOrchestrator:
    def __init__(
        self,
        store: EnvironmentStore,
        runtime: ServiceRuntime,
        health_checker: HealthChecker,
    ) -> None:
        self.store = store
        self.runtime = runtime
        self.health_checker = health_checker
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def status(self, environment_id: str) -> EnvironmentStatus:
        definition = self.store.get(environment_id)
        return await self._status_definition(definition)

    async def ensure(self, environment_id: str) -> EnvironmentStatus:
        async with self._locks[environment_id]:
            definition = self.store.get(environment_id)
            for service in definition.ordered_services():
                healthy, _ = await self.health_checker.check(service.health)
                if healthy:
                    continue
                if service.start is None:
                    raise automation_error(
                        ErrorClassification.HEALTH_CHECK_FAILED,
                        "an externally managed service is unhealthy",
                        environment_id=environment_id,
                        service_id=service.id,
                    )
                await self._start_with_recovery(environment_id, service)
            result = await self._status_definition(definition)
            self._require_healthy(result)
            return result

    async def restart(
        self, environment_id: str, service_ids: tuple[str, ...] | None = None
    ) -> EnvironmentStatus:
        async with self._locks[environment_id]:
            definition = self.store.get(environment_id)
            selected = self._select_services(definition, service_ids)
            if service_ids is not None:
                selected = self._include_dependents(definition, selected)
            for service in reversed(selected):
                if service.management == "external":
                    raise automation_error(
                        ErrorClassification.SERVICE_START_FAILED,
                        "an externally managed service cannot be restarted",
                        environment_id=environment_id,
                        service_id=service.id,
                    )
                if service.management == "command" or self.runtime.is_running(service.id):
                    try:
                        await self.runtime.stop(service)
                    except (OSError, ValueError) as exc:
                        raise automation_error(
                            ErrorClassification.SERVICE_CONTROL_FAILED,
                            "declared service stop command failed",
                            environment_id=environment_id,
                            service_id=service.id,
                            cause=str(exc),
                        ) from exc
            for service in selected:
                if service.start is None:
                    raise automation_error(
                        ErrorClassification.SERVICE_START_FAILED,
                        "service has no declared start command",
                        environment_id=environment_id,
                        service_id=service.id,
                    )
                await self._start_with_recovery(environment_id, service)
            result = await self._status_definition(definition)
            self._require_healthy(result)
            return result

    async def logs(
        self, environment_id: str, service_id: str | None, tail_lines: int
    ) -> dict[str, tuple[str, ...]]:
        definition = self.store.get(environment_id)
        selected = self._select_services(
            definition, (service_id,) if service_id is not None else None
        )
        try:
            result = {
                service.id: await self.runtime.logs(service, tail_lines)
                for service in selected
            }
        except (OSError, ValueError) as exc:
            raise automation_error(
                ErrorClassification.LOG_UNAVAILABLE,
                "declared service logs could not be collected",
                environment_id=environment_id,
                service_id=service_id,
                cause=str(exc),
            ) from exc
        if (
            service_id is not None
            and not result[service_id]
            and not self.runtime.is_managed(service_id)
        ):
            raise automation_error(
                ErrorClassification.LOG_UNAVAILABLE,
                "logs are unavailable for a service not started by this orchestrator",
                environment_id=environment_id,
                service_id=service_id,
            )
        return result

    async def _start_with_recovery(
        self, environment_id: str, service: ServiceDefinition
    ) -> None:
        attempts = 1 + service.recovery.max_restart_attempts
        last_detail: str | None = None
        for attempt in range(1, attempts + 1):
            try:
                if self.runtime.is_running(service.id):
                    await self.runtime.stop(service)
                await self.runtime.start(service)
            except (OSError, ValueError) as exc:
                last_detail = str(exc)
            else:
                healthy, last_detail = await self._wait_until_healthy(service)
                if healthy:
                    return
            if attempt < attempts:
                await asyncio.sleep(service.poll_interval_ms / 1000)
        raise automation_error(
            ErrorClassification.RECOVERY_EXHAUSTED,
            "service did not become healthy within the bounded recovery policy",
            environment_id=environment_id,
            service_id=service.id,
            attempts=attempts,
            detail=last_detail,
        )

    async def _wait_until_healthy(
        self, service: ServiceDefinition
    ) -> tuple[bool, str | None]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + service.startup_timeout_ms / 1000
        last_detail: str | None = None
        while True:
            healthy, last_detail = await self.health_checker.check(service.health)
            if healthy:
                return True, None
            if loop.time() >= deadline or (
                service.management == "process" and not self.runtime.is_running(service.id)
            ):
                return False, last_detail
            await asyncio.sleep(service.poll_interval_ms / 1000)

    async def _status_definition(
        self, definition: EnvironmentDefinition
    ) -> EnvironmentStatus:
        statuses: list[ServiceStatus] = []
        for service in definition.ordered_services():
            healthy, detail = await self.health_checker.check(service.health)
            statuses.append(
                ServiceStatus(
                    service_id=service.id,
                    management=service.management,
                    status="healthy" if healthy else "unhealthy",
                    managed=self.runtime.is_managed(service.id),
                    running=self.runtime.is_running(service.id),
                    pid=self.runtime.pid(service.id),
                    detail=detail,
                )
            )
        return EnvironmentStatus(
            environment_id=definition.id,
            status="healthy"
            if all(item.status == "healthy" for item in statuses)
            else "unhealthy",
            services=tuple(statuses),
        )

    def _select_services(
        self,
        definition: EnvironmentDefinition,
        service_ids: Iterable[str] | None,
    ) -> tuple[ServiceDefinition, ...]:
        ordered = definition.ordered_services()
        if service_ids is None:
            return ordered
        requested = set(service_ids)
        known = {service.id for service in ordered}
        unknown = requested - known
        if unknown:
            raise automation_error(
                ErrorClassification.VALIDATION_ERROR,
                "requested environment service does not exist",
                environment_id=definition.id,
                service_ids=sorted(unknown),
            )
        return tuple(service for service in ordered if service.id in requested)

    def _require_healthy(self, status: EnvironmentStatus) -> None:
        if status.status == "healthy":
            return
        unhealthy = [
            service.service_id for service in status.services if service.status != "healthy"
        ]
        raise automation_error(
            ErrorClassification.HEALTH_CHECK_FAILED,
            "environment did not remain healthy after the operation",
            environment_id=status.environment_id,
            service_ids=unhealthy,
        )

    def _include_dependents(
        self,
        definition: EnvironmentDefinition,
        selected: tuple[ServiceDefinition, ...],
    ) -> tuple[ServiceDefinition, ...]:
        selected_ids = {service.id for service in selected}
        ordered = definition.ordered_services()
        changed = True
        while changed:
            changed = False
            for service in ordered:
                if service.id not in selected_ids and selected_ids.intersection(
                    service.depends_on
                ):
                    selected_ids.add(service.id)
                    changed = True
        return tuple(service for service in ordered if service.id in selected_ids)
