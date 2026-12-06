"""Machine-readable JSON reporter."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel


def render_json(data: BaseModel | list[BaseModel] | dict[str, Any]) -> str:
    """Serialize a Pydantic model, list of models, or dict as formatted JSON."""
    if isinstance(data, BaseModel):
        return data.model_dump_json(indent=2)
    if isinstance(data, list):
        dumped = [item.model_dump(mode="json") if isinstance(item, BaseModel) else item for item in data]
        return json.dumps(dumped, indent=2)
    return json.dumps(data, indent=2)
