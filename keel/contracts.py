from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Request = Annotated[str, Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')]
Grip = Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')]
Site = Literal['flint', 'mica']
Policy = Literal['address', 'narrow']


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Reservation(Payload):
    request: Request
    owner: Request
    length: int = Field(ge=1, le=8192)
    alignment: int = Field(ge=1, le=1024)
    hold_seconds: int = Field(ge=1, le=120)

    @field_validator('alignment')
    @classmethod
    def power_of_two(cls, value):
        if value & (value - 1):
            raise ValueError('alignment must be a power of two')
        return value


class Change(Payload):
    request: Request
    owner: Request
    grip: Grip


class Sweep(Payload):
    request: Request
    limit: int = Field(ge=1, le=64)


class Span(Payload):
    request: Request
    lo: int = Field(ge=0, le=8192)
    hi: int = Field(ge=1, le=8192)

    @model_validator(mode='after')
    def ordered(self):
        if self.hi <= self.lo:
            raise ValueError('hi must exceed lo')
        return self


class FaultReport(Span):
    recorded_ms: int = Field(ge=0)


class Retest(Span):
    collected_ms: int = Field(ge=0)


class Settings(Payload):
    revision: int = Field(ge=1)
    policy: Policy
    paused: bool


class Switch(Payload):
    epoch: int = Field(ge=1)


class Replay(Payload):
    sequence: int = Field(ge=1)
