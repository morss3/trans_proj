from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, NaiveDatetime, model_validator

from contract import TransportType, Severity


class IncidentForm(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    route: int = Field(gt=0, le=2147483647)
    transport: TransportType
    reason: str = Field(min_length=3, max_length=500)
    street: str | None = Field(default=None, max_length=120)
    severity: Severity | None = None
    notification: str = Field(default="", max_length=600)
    start_time: NaiveDatetime
    expected_end_time: NaiveDatetime | None = None
    block_from: str | None = Field(default=None, max_length=160)
    block_to: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def check_times(self):
        if self.expected_end_time and self.expected_end_time <= self.start_time:
            raise ValueError("Окончание должно быть позже начала")
        return self


def form_values(item):
    return {key: value.isoformat(timespec="seconds") if isinstance(value, datetime) else value or ""
            for key in IncidentForm.model_fields if (value := getattr(item, key, None)) is not None}
