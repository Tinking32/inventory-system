"""Bounded assistant messages and typed, read-only inventory tools."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.schemas.inventory_query import MAX_INTEGER
from app.schemas.natural_query import QueryParameters


class AssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)
    warehouse_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER, strict=True)


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    warehouse_reference: str | None = Field(default=None, min_length=1, max_length=100)


class InventoryArguments(ToolArguments):
    search: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    low_stock_only: bool = Field(default=False, strict=True)
    min_quantity: int | None = Field(default=None, ge=0, le=MAX_INTEGER, strict=True)
    max_quantity: int | None = Field(default=None, ge=0, le=MAX_INTEGER, strict=True)
    include_archived: bool = Field(default=False, strict=True)
    sort_by: Literal["name", "quantity", "price", "reference_value"] = "name"
    order: Literal["asc", "desc"] = "asc"
    page: int = Field(default=1, ge=1, le=1_000_000, strict=True)
    page_size: int = Field(default=20, ge=1, le=50, strict=True)


class ConsumptionArguments(ToolArguments):
    query: QueryParameters = Field(default_factory=QueryParameters)


class HistoryArguments(ToolArguments):
    search: str | None = Field(default=None, min_length=1, max_length=100)
    movement_type: (
        Literal["opening", "inbound", "outbound", "adjustment", "transfer_in", "transfer_out"]
        | None
    ) = None
    window_days: int = Field(default=30, ge=1, le=365, strict=True)
    limit: int = Field(default=20, ge=1, le=50, strict=True)


TOOL_ARGUMENTS = {
    "inventory": InventoryArguments,
    "consumption": ConsumptionArguments,
    "history": HistoryArguments,
}


class AnswerStep(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["answer", "clarify"]
    answer: str = Field(min_length=1, max_length=6000)


class ToolStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tool"]
    tool: Literal["inventory", "consumption", "history"]
    arguments: dict


STEP = TypeAdapter(Annotated[AnswerStep | ToolStep, Field(discriminator="kind")])


class AssistantEvidence(BaseModel):
    tool: Literal["inventory", "consumption", "history"]
    warehouse_id: int
    data: dict


class AssistantRoute(BaseModel):
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_:./-]{0,99}$")
    tier: Literal["fast", "standard", "reasoning"]
    source: Literal["rule", "ml", "uncertain", "llm", "fallback", "manual"]
    calls: int = Field(ge=1, le=3)


class AssistantResponse(BaseModel):
    status: Literal["answered", "clarification_required"]
    answer: str
    mode: Literal["llm"] = "llm"
    evidence: list[AssistantEvidence] = Field(default_factory=list)
    model_requests: int
    routes: list[AssistantRoute] = Field(default_factory=list, max_length=4)
