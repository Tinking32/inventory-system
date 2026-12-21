"""Only the server resolves entities and signs an executable outbound preview."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.schemas.natural_query import WarehouseChoice
from app.schemas.product import MAX_INTEGER
from app.schemas.warehouse import MovementResponse


class OutboundPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)
    warehouse_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER, strict=True)
    product_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER, strict=True)


class OutboundPlan(BaseModel):
    # Expose the cross-field contract to the model's JSON Schema as well as
    # validating it at runtime. A root-only validator hid these conditions.
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"status": {"const": "ready"}}, "required": ["status"]},
                    "then": {
                        "required": ["quantity", "unit"],
                        "properties": {
                            "quantity": {"type": "integer", "minimum": 1, "maximum": MAX_INTEGER},
                            "unit": {"enum": ["件", "个"]},
                            "message": {"type": "null"},
                        },
                    },
                    "else": {
                        "required": ["message"],
                        "properties": {
                            "quantity": {"type": "null"},
                            "unit": {"type": "null"},
                            "message": {"type": "string", "minLength": 1, "maxLength": 300},
                        },
                    },
                }
            ]
        },
    )
    status: Literal["ready", "clarification_required", "unsupported"]
    warehouse_reference: str | None = Field(default=None, min_length=1, max_length=100)
    product_reference: str | None = Field(default=None, min_length=1, max_length=100)
    quantity: int | None = Field(
        default=None, ge=1, le=MAX_INTEGER, strict=True, validate_default=True
    )
    unit: Literal["件", "个"] | None = Field(default=None, validate_default=True)
    reason: str | None = Field(default=None, min_length=1, max_length=300)
    message: str | None = Field(default=None, min_length=1, max_length=300, validate_default=True)

    @field_validator("quantity", "unit")
    @classmethod
    def executable_fields(cls, value, info: ValidationInfo):
        status = info.data.get("status")
        if status == "ready" and value is None:
            raise PydanticCustomError(
                "ready_" + info.field_name + "_required", "Ready plan field is required"
            )
        if status in {"clarification_required", "unsupported"} and value is not None:
            raise PydanticCustomError(
                "nonready_" + info.field_name + "_forbidden", "Non-ready plan field must be null"
            )
        return value

    @field_validator("message")
    @classmethod
    def message_matches_status(cls, value, info: ValidationInfo):
        status = info.data.get("status")
        if status == "ready" and value is not None:
            raise PydanticCustomError("ready_message_forbidden", "Ready plan message must be null")
        if status in {"clarification_required", "unsupported"} and value is None:
            raise PydanticCustomError(
                "nonready_message_required", "Non-ready plan needs a clarification or refusal"
            )
        return value


class ProductChoice(BaseModel):
    id: int
    sku: str
    name: str


class PreviewClaims(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["inventory-outbound-preview-v1"]
    iss: Literal["inventory-system"]
    aud: Literal["inventory-outbound-confirm"]
    jti: str = Field(pattern=r"^[0-9a-f]{32}$")
    iat: int = Field(ge=0, strict=True)
    exp: int = Field(ge=0, strict=True)
    actor_id: int = Field(ge=1, strict=True)
    warehouse_id: int = Field(ge=1, strict=True)
    warehouse_code: str = Field(min_length=1, max_length=50)
    warehouse_name: str = Field(min_length=1, max_length=100)
    product_id: int = Field(ge=1, strict=True)
    sku: str = Field(min_length=1, max_length=100)
    product_name: str = Field(min_length=1, max_length=100)
    quantity: int = Field(ge=1, le=MAX_INTEGER, strict=True)
    reason: str = Field(min_length=1, max_length=500)
    stock_before: int = Field(ge=0, le=MAX_INTEGER, strict=True)
    balance_version: int = Field(ge=0, strict=True)


class OutboundPreview(BaseModel):
    warehouse: WarehouseChoice
    product: ProductChoice
    quantity: int
    reason: str
    stock_before: int
    stock_after: int
    expires_at: str
    preview_token: str


class OutboundPreviewResponse(BaseModel):
    status: Literal["preview_ready", "clarification_required", "unsupported"]
    message: str
    warehouse_choices: list[WarehouseChoice] = Field(default_factory=list)
    product_choices: list[ProductChoice] = Field(default_factory=list)
    preview: OutboundPreview | None = None


class OutboundConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_token: str = Field(min_length=1, max_length=6000)
    confirmed: bool = Field(strict=True)

    @model_validator(mode="after")
    def explicit_confirmation(self):
        if self.confirmed is not True:
            raise ValueError("Explicit user confirmation is required")
        return self


class OutboundReceipt(BaseModel):
    status: Literal["completed"] = "completed"
    created: bool
    movement: MovementResponse
