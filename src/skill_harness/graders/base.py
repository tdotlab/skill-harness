"""Base grader interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from skill_harness.models import GoldenPrompt, RunnerOutput


class BaseGrader(ABC):
    """Abstract base class for evaluation graders."""

    @abstractmethod
    def grade(self, prompt: GoldenPrompt, output: RunnerOutput, **kwargs: Any) -> Any:
        """Grade a model output against a GoldenPrompt."""
