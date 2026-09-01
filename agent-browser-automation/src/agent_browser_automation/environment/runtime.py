import asyncio
import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from agent_browser_automation.shared.redaction import DEFAULT_REDACTOR, Redactor

from .models import CommandDefinition, ServiceDefinition

MAX_LOG_LINES = 5000
MAX_LOG_LINE_LENGTH = 4000


class ServiceRuntime(Protocol):
    async def start(self, service: ServiceDefinition) -> None: ...

    async def stop(self, service: ServiceDefinition) -> None: ...

    def is_managed(self, service_id: str) -> bool: ...

    def is_running(self, service_id: str) -> bool: ...

    def pid(self, service_id: str) -> int | None: ...

    async def logs(
        self, service: ServiceDefinition, tail_lines: int
    ) -> tuple[str, ...]: ...


@dataclass
class _ManagedProcess:
    service: ServiceDefinition
    process: asyncio.subprocess.Process
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_LOG_LINES))
    readers: tuple[asyncio.Task[None], ...] = ()


class SubprocessServiceRuntime:
    def __init__(self, project_root: Path, redactor: Redactor = DEFAULT_REDACTOR) -> None:
        self.project_root = Path(project_root).resolve()
        self.redactor = redactor
        self._processes: dict[str, _ManagedProcess] = {}
        self._controlled_services: set[str] = set()
        self._command_logs: dict[str, deque[str]] = {}

    async def start(self, service: ServiceDefinition) -> None:
        if self.is_running(service.id):
            return
        if service.start is None:
            raise ValueError(f"service {service.id!r} has no declared start command")
        if service.management == "command":
            await self._execute_command(service.id, service.start, "start")
            self._controlled_services.add(service.id)
            return
        if service.management != "process":
            raise ValueError(f"service {service.id!r} is externally managed")
        command = service.start
        cwd = self._resolve_working_directory(command.working_directory)
        executable = self._resolve_executable(command.executable)
        creationflags = 0
        if os.name == "nt":
            creationflags = 0x08000000  # CREATE_NO_WINDOW
        process = await asyncio.create_subprocess_exec(
            executable,
            *command.arguments,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        previous = self._processes.get(service.id)
        managed = _ManagedProcess(
            service=service,
            process=process,
            lines=previous.lines if previous is not None else deque(maxlen=MAX_LOG_LINES),
        )
        readers: list[asyncio.Task[None]] = []
        if process.stdout is not None:
            readers.append(
                asyncio.create_task(self._read_stream(process.stdout, managed, "stdout"))
            )
        if process.stderr is not None:
            readers.append(
                asyncio.create_task(self._read_stream(process.stderr, managed, "stderr"))
            )
        managed.readers = tuple(readers)
        self._processes[service.id] = managed

    async def stop(self, service: ServiceDefinition) -> None:
        if service.management == "command":
            if service.stop is None:
                raise ValueError(f"service {service.id!r} has no declared stop command")
            await self._execute_command(service.id, service.stop, "stop")
            self._controlled_services.add(service.id)
            return
        if service.management != "process":
            raise ValueError(f"service {service.id!r} is externally managed")
        managed = self._processes.get(service.id)
        if managed is None or managed.process.returncode is not None:
            return
        try:
            managed.process.terminate()
        except ProcessLookupError:
            await managed.process.wait()
            return
        try:
            await asyncio.wait_for(
                managed.process.wait(), timeout=service.stop_timeout_ms / 1000
            )
        except TimeoutError:
            try:
                managed.process.kill()
            except ProcessLookupError:
                pass
            await managed.process.wait()
        if managed.readers:
            await asyncio.gather(*managed.readers, return_exceptions=True)

    def is_managed(self, service_id: str) -> bool:
        return service_id in self._processes or service_id in self._controlled_services

    def is_running(self, service_id: str) -> bool:
        managed = self._processes.get(service_id)
        return managed is not None and managed.process.returncode is None

    def pid(self, service_id: str) -> int | None:
        managed = self._processes.get(service_id)
        if managed is None or managed.process.returncode is not None:
            return None
        return managed.process.pid

    async def logs(
        self, service: ServiceDefinition, tail_lines: int
    ) -> tuple[str, ...]:
        if service.management == "command" and service.logs is not None:
            await self._execute_command(service.id, service.logs, "logs")
        managed = self._processes.get(service.id)
        if managed is not None:
            return tuple(managed.lines)[-tail_lines:]
        return tuple(self._command_logs.get(service.id, ()))[-tail_lines:]

    async def close(self) -> None:
        for managed in tuple(self._processes.values()):
            await self.stop(managed.service)

    async def _read_stream(
        self,
        stream: asyncio.StreamReader,
        managed: _ManagedProcess,
        source: str,
    ) -> None:
        while line := await stream.readline():
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            redacted = self.redactor.redact_text(text, limit=MAX_LOG_LINE_LENGTH)
            managed.lines.append(f"[{source}] {redacted}")

    async def _execute_command(
        self,
        service_id: str,
        command: CommandDefinition,
        operation: str,
    ) -> None:
        cwd = self._resolve_working_directory(command.working_directory)
        executable = self._resolve_executable(command.executable)
        creationflags = 0x08000000 if os.name == "nt" else 0
        process = await asyncio.create_subprocess_exec(
            executable,
            *command.arguments,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        output = self._command_logs.setdefault(
            service_id, deque(maxlen=MAX_LOG_LINES)
        )
        readers: list[asyncio.Task[None]] = []
        if process.stdout is not None:
            readers.append(
                asyncio.create_task(
                    self._read_command_stream(process.stdout, output, f"{operation}:stdout")
                )
            )
        if process.stderr is not None:
            readers.append(
                asyncio.create_task(
                    self._read_command_stream(process.stderr, output, f"{operation}:stderr")
                )
            )
        try:
            return_code = await asyncio.wait_for(
                process.wait(), timeout=command.timeout_ms / 1000
            )
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise ValueError(
                f"{operation} command timed out after {command.timeout_ms} ms"
            ) from exc
        finally:
            if readers:
                await asyncio.gather(*readers, return_exceptions=True)
        if return_code != 0:
            detail = output[-1] if output else "no command output"
            raise ValueError(
                f"{operation} command exited with code {return_code}: {detail}"
            )

    async def _read_command_stream(
        self,
        stream: asyncio.StreamReader,
        output: deque[str],
        source: str,
    ) -> None:
        while line := await stream.readline():
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            redacted = self.redactor.redact_text(text, limit=MAX_LOG_LINE_LENGTH)
            output.append(f"[{source}] {redacted}")

    def _resolve_working_directory(self, raw: str) -> Path:
        path = Path(raw)
        resolved = path.resolve() if path.is_absolute() else (self.project_root / path).resolve()
        if resolved != self.project_root and self.project_root not in resolved.parents:
            raise ValueError("service working_directory must stay within the project root")
        if not resolved.is_dir():
            raise ValueError(f"service working_directory does not exist: {resolved}")
        return resolved

    def _resolve_executable(self, raw: str) -> str:
        path = Path(raw)
        if not path.is_absolute() and path.parent == Path("."):
            return raw
        resolved = path.resolve() if path.is_absolute() else (self.project_root / path).resolve()
        if resolved != self.project_root and self.project_root not in resolved.parents:
            raise ValueError("service executable path must stay within the project root")
        if not resolved.is_file():
            raise ValueError(f"service executable does not exist: {resolved}")
        return str(resolved)
