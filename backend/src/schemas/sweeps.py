from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import SweepDirection


class Reading(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    lead_cp: float = Field(ge=-2, le=2)
    trail_cp: float = Field(ge=-2, le=2)
    incidence_deg: float = Field(ge=-18, le=18)


class OrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    pattern_run_id: UUID
    angles: list[float] = Field(min_length=1, max_length=181)
    neighbors: int = Field(8, ge=5, le=15)


class ReadingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    angle_index: int = Field(ge=0, le=180)
    direction: SweepDirection
    reading: Reading


class ReclassifyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    angle_index: int = Field(ge=0, le=180)
    mode: str = Field(min_length=1, max_length=48)
    note: str = Field(min_length=8, max_length=600)


class AdvanceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_position: int | None = Field(None, ge=-1, le=180)


class OrderItem(BaseModel):
    id: UUID
    name: str
    pattern_run_id: UUID
    angles: list[float]
    neighbors: int
    created_by: UUID
    created_at: datetime
