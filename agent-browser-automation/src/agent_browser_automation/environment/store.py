import json
from pathlib import Path

from pydantic import ValidationError

from agent_browser_automation.shared.classifications import ErrorClassification
from agent_browser_automation.shared.errors import automation_error

from .models import EnvironmentDefinition


class EnvironmentStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def get(self, environment_id: str) -> EnvironmentDefinition:
        matches = [item for item in self.list() if item.id == environment_id]
        if not matches:
            raise automation_error(
                ErrorClassification.ENVIRONMENT_NOT_FOUND,
                "environment definition was not found",
                environment_id=environment_id,
            )
        if len(matches) > 1:
            raise automation_error(
                ErrorClassification.ENVIRONMENT_INVALID,
                "environment id must be unique",
                environment_id=environment_id,
            )
        return matches[0]

    def list(self) -> list[EnvironmentDefinition]:
        if not self.root.is_dir():
            return []
        definitions: list[EnvironmentDefinition] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                definition = EnvironmentDefinition.model_validate(raw)
            except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
                raise automation_error(
                    ErrorClassification.ENVIRONMENT_INVALID,
                    "environment definition is invalid",
                    path=str(path),
                    cause=str(exc),
                ) from exc
            definitions.append(definition)
        ids = [item.id for item in definitions]
        if len(ids) != len(set(ids)):
            raise automation_error(
                ErrorClassification.ENVIRONMENT_INVALID,
                "environment ids must be unique",
            )
        return definitions
