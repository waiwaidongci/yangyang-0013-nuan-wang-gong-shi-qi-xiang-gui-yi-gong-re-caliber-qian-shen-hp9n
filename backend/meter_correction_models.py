from datetime import date, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator


class CorrectedReading(BaseModel):
    before_reading: Decimal = Field(ge=0, le=100000000, decimal_places=3)
    after_reading: Decimal = Field(ge=0, le=100000000, decimal_places=3)
    rollover: bool = False


class MeterCorrection(BaseModel):
    """一次改两日的交班表底勘误：昨日 (first_day) 与今日 (second_day)。"""

    first_day: date
    second_day: date
    expected_first_revision: int = Field(gt=0)
    expected_second_revision: int = Field(gt=0)
    first_reading: CorrectedReading
    second_reading: CorrectedReading
    idempotency_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]{8,64}$")
    reason: str = Field(min_length=4, max_length=220)
    source_ref: str = Field(min_length=4, max_length=100)

    @model_validator(mode="after")
    def adjacent_days(self):
        if self.second_day - self.first_day != timedelta(days=1):
            raise ValueError("勘误必须覆盖相邻两个自然日")
        if self.first_reading.after_reading != self.second_reading.before_reading:
            raise ValueError("昨日尾数须与今日首数一致")
        return self
