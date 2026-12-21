"""Untrusted model plans are validated before any inventory query runs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.inventory_query import (
    MAX_INTEGER,
    InventoryQueryRequest,
    InventoryQueryResponse,
    QuantityComparison,
    SortField,
    StockComparison,
)


class NaturalQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=1000)
    warehouse_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER, strict=True)

    @model_validator(mode="after")
    def nonblank(self):
        self.question = self.question.strip()
        if not self.question:
            raise ValueError("Question must not be blank")
        return self


class QueryParameters(BaseModel):
    """Same filters as batch 3; warehouse identity is always resolved by Python."""

    model_config = ConfigDict(extra="forbid")
    window_days: int | None = Field(default=None, ge=1, le=365, strict=True)
    start_at: str | None = Field(default=None, max_length=50)
    end_at: str | None = Field(default=None, max_length=50)
    outbound_filter: QuantityComparison | None = None
    stock_filter: StockComparison | None = None
    include_archived: bool = Field(
        default=False,
        strict=True,
        description="Include inactive/archived catalog products ONLY when explicitly requested. Zero stock or no outbound does not mean archived.",
    )
    sort_by: SortField = "outbound_quantity"
    order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1, le=1_000_000, strict=True)
    page_size: int = Field(default=20, ge=1, le=100, strict=True)


class ModelPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ready", "clarification_required", "unsupported"]
    warehouse_reference: str | None = Field(default=None, min_length=1, max_length=100)
    query: QueryParameters | None = None
    message: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def consistent_status(self):
        if self.status == "ready":
            if self.query is None or self.message is not None:
                raise ValueError("Ready plans require query parameters and no message")
        elif self.query is not None or self.message is None:
            raise ValueError("Non-ready plans require a message and no query")
        return self


class WarehouseChoice(BaseModel):
    id: int
    code: str
    name: str


class NaturalQueryResponse(BaseModel):
    status: Literal["completed", "clarification_required", "unsupported"]
    mode: Literal["llm"] = "llm"
    message: str
    warehouse_choices: list[WarehouseChoice] = Field(default_factory=list)
    query: InventoryQueryRequest | None = None
    report: InventoryQueryResponse | None = None
