from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.product import MAX_INTEGER


class WarehouseCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    code: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100)


class WarehouseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    active: bool
    is_default: bool


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["viewer", "operator", "manager"]


class MembershipResponse(MembershipUpdate):
    model_config = ConfigDict(from_attributes=True)
    user_id: int
    warehouse_id: int


class MovementCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    product_id: int = Field(ge=1)
    quantity_change: int = Field(ge=-MAX_INTEGER, le=MAX_INTEGER, strict=True)
    movement_type: Literal["inbound", "outbound", "adjustment"] = Field(
        description="outbound is completed consumption/issue; opening, inbound and adjustments are excluded from consumption statistics"
    )
    reason: str = Field(min_length=1, max_length=500)
    request_key: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_direction(self):
        if (
            self.quantity_change == 0
            or (self.movement_type == "inbound" and self.quantity_change < 0)
            or (self.movement_type == "outbound" and self.quantity_change > 0)
        ):
            raise ValueError("Movement direction must match a nonzero quantity change")
        return self


class MovementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    warehouse_id: int
    product_id: int
    quantity_change: int
    movement_type: str
    balance_after: int
    occurred_at: datetime
    actor_id: int | None
    actor_username: str
    reason: str
    request_key: str
