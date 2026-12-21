"""Fixed query contract, reusable by a later language-parser adapter."""

from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

MAX_INTEGER = 2_147_483_647
MAX_AGGREGATE = 9_223_372_036_854_775_807
MAX_WINDOW_DAYS = 365
ComparisonOperator = Literal["gt", "gte", "lt", "lte", "eq"]
SortField = Literal["outbound_quantity", "current_stock", "name", "sku", "last_outbound_at"]


class QuantityComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operator: ComparisonOperator
    value: int = Field(ge=0, le=MAX_AGGREGATE, strict=True)


class StockComparison(QuantityComparison):
    value: int = Field(ge=0, le=MAX_INTEGER, strict=True)


class InventoryQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: int = Field(ge=1, le=MAX_INTEGER, strict=True)
    window_days: int | None = Field(default=None, ge=1, le=MAX_WINDOW_DAYS, strict=True)
    start_at: AwareDatetime | None = None
    end_at: AwareDatetime | None = None
    outbound_filter: QuantityComparison | None = None
    stock_filter: StockComparison | None = None
    include_archived: bool = Field(default=False, strict=True)
    sort_by: SortField = "outbound_quantity"
    order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1, le=1_000_000, strict=True)
    page_size: int = Field(default=20, ge=1, le=100, strict=True)

    @model_validator(mode="after")
    def validate_period(self):
        explicit = self.start_at is not None or self.end_at is not None
        if explicit:
            if self.window_days is not None:
                raise ValueError("Use window_days or start_at/end_at, not both")
            if self.start_at is None or self.end_at is None:
                raise ValueError("Explicit ranges require both start_at and end_at")
            if self.start_at >= self.end_at:
                raise ValueError("start_at must precede end_at")
            if self.end_at - self.start_at > timedelta(days=MAX_WINDOW_DAYS):
                raise ValueError("Time range must not exceed 365 days")
        return self


class QueryPeriod(BaseModel):
    start_at: AwareDatetime
    end_at: AwareDatetime
    window_days: int | None
    boundary: Literal["start_inclusive_end_exclusive"] = "start_inclusive_end_exclusive"


class QueryConditions(BaseModel):
    outbound_filter: QuantityComparison | None
    stock_filter: StockComparison | None
    include_archived: bool


class InventoryQueryItem(BaseModel):
    product_id: int
    sku: str
    name: str
    active: bool
    warehouse_id: int
    current_stock: int
    low_stock_threshold: int
    balance_version: int
    stock_updated_at: AwareDatetime
    outbound_quantity: int
    outbound_operations: int
    last_outbound_at: AwareDatetime | None


class InventoryQuerySummary(BaseModel):
    matched_products: int
    outbound_quantity: int
    current_stock: int
    outbound_operations: int


class InventoryQueryResponse(BaseModel):
    warehouse_id: int
    warehouse_code: str
    warehouse_name: str
    metric: Literal["gross_consumption_outbound"] = "gross_consumption_outbound"
    stock_basis: Literal["current_balance"] = "current_balance"
    period: QueryPeriod
    conditions: QueryConditions
    items: list[InventoryQueryItem]
    summary: InventoryQuerySummary
    total: int
    page: int
    page_size: int
    page_count: int
    generated_at: AwareDatetime
