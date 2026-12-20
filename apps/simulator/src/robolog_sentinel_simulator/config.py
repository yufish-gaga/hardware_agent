"""Validated simulator configuration."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ScenarioName(StrEnum):
    NORMAL = "normal"
    MOTOR_STALL = "motor_stall"
    MOTOR_OVERHEAT = "motor_overheat"
    IMU_DRIFT = "imu_drift"
    IMU_IMPACT = "imu_impact"
    CAMERA_FRAME_DROP = "camera_frame_drop"
    CROSS_COMPONENT_FAILURE = "cross_component_failure"


class TransportConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    burst_multiplier: int = Field(default=1, ge=1, le=20)
    burst_fraction: float = Field(default=0.0, ge=0.0, le=1.0)
    out_of_order_fraction: float = Field(default=0.0, ge=0.0, le=0.5)
    duplicate_fraction: float = Field(default=0.0, ge=0.0, le=0.5)
    catch_up_fraction: float = Field(default=0.0, ge=0.0, le=0.5)
    catch_up_delay_seconds: int = Field(default=300, ge=1, le=86_400)


class ScenarioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: ScenarioName
    duration_seconds: int = Field(default=10, ge=2, le=3_600)
    rate_per_second: int = Field(default=1, ge=1, le=100)


class SimulationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    seed: int = Field(default=20261008, ge=0)
    start_time: datetime
    tenant_id: str = Field(default="tenant_demo", pattern=r"^[a-zA-Z0-9_.:-]+$")
    vendors: list[str] = Field(min_length=1)
    robots_per_vendor: int = Field(default=1, ge=1, le=50)
    scenarios: list[ScenarioConfig] = Field(min_length=1)
    transport: TransportConfig = Field(default_factory=TransportConfig)

    @field_validator("start_time")
    @classmethod
    def start_time_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("start_time must include a timezone")
        return value

    @field_validator("vendors")
    @classmethod
    def supported_vendors_only(cls, value: list[str]) -> list[str]:
        supported = {"aurora", "nebula"}
        unknown = set(value) - supported
        if unknown:
            raise ValueError(f"unsupported vendors: {sorted(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("vendors must be unique")
        return value
