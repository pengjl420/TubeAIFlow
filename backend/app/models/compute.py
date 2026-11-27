from sqlmodel import Field, SQLModel
from app.shared.time import utc_now_iso


class ComputeConnection(SQLModel, table=True):
    __tablename__ = "compute_connections"

    id: str = Field(primary_key=True)
    name: str
    provider: str = "compute.compshare"
    region: str = ""
    zone: str = ""
    project_id: str = ""
    instance_id: str = ""
    credential_id: str
    config_version: int = 1
    management_mode: str = "manual"
    created_at: str = Field(default_factory=utc_now_iso)


class ComputePowerSchedule(SQLModel, table=True):
    __tablename__ = "compute_power_schedules"

    id: str = Field(primary_key=True)
    connection_id: str = Field(foreign_key="compute_connections.id")
    instance_id: str
    action: str
    scheduled_at: int
    deadline_at: int
    status: str = "pending"
    started_at: int | None = None
    finished_at: int | None = None
    result: str = ""
