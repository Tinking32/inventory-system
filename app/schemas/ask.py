from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    warehouse_id: int | None = Field(default=None, ge=1)
    question: str = Field(
        ..., min_length=1, max_length=500, examples=["Which products are low on stock?"]
    )


class AskResponse(BaseModel):
    warehouse_id: int
    question: str
    query_type: str
    results: list[dict]
    response_text: str
    mode: str = "mock"

    model_config = {"from_attributes": True}
