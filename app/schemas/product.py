from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

MAX_INTEGER = 2_147_483_647


class ProductCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=100, examples=["Wireless Mouse"])
    description: str = Field(default="", max_length=500)
    quantity: int = Field(ge=0, le=MAX_INTEGER)
    price: FiniteFloat = Field(ge=0)
    low_stock_threshold: int = Field(default=20, ge=0, le=MAX_INTEGER)
    category_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER)
    sku: str | None = Field(default=None, min_length=1, max_length=100)


class ProductUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    quantity: int | None = Field(default=None, ge=0, le=MAX_INTEGER)
    price: FiniteFloat | None = Field(default=None, ge=0)
    low_stock_threshold: int | None = Field(default=None, ge=0, le=MAX_INTEGER)
    category_id: int | None = Field(default=None, ge=1, le=MAX_INTEGER)
    balance_version: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def reject_null_required_fields(self):
        for field in self.model_fields_set - {"category_id", "balance_version"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    warehouse_id: int
    balance_version: int
    name: str
    description: str
    quantity: int
    price: float
    low_stock_threshold: int
    category_id: int | None
    created_at: datetime
    updated_at: datetime
    is_low_stock: bool


class ProductListResponse(BaseModel):
    items: list[ProductResponse]
    total: int
    page: int
    page_size: int
