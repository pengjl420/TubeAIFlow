from sqlmodel import Field, SQLModel


class CloudGPUInstance(SQLModel, table=True):
    __tablename__ = "cloud_gpu_instances"

    visual_port: int = Field(primary_key=True, foreign_key="shot_image_connections.port")
    compute_connection_id: str = Field(foreign_key="compute_connections.id")
    instance_id: str = Field(unique=True)
    gpu_uuid: str = Field(unique=True)
    narration_local_port: int = Field(unique=True)
    narration_remote_port: int = 8191
    owner: str = ""
    first_dispatch: bool = False
    visual_batch_id: str = ""
    visual_phase: str = ""
    transition: str = ""
    lease_until: float = 0
    retry_at: float = 0
    power_state: str = ""
    power_requested_at: float = 0
    message: str = ""


class GPUDispatch(SQLModel, table=True):
    """One durable admission fence for all ports of the single-GPU scheduler."""

    __tablename__ = "gpu_dispatch"

    id: int = Field(default=1, primary_key=True)
    port: int = 0
    forward: int = 0
    phase: str = ""
    generation: int = 0
    claim: str = ""
    expires: float = 0
    retry_at: float = 0
    error: str = ""
    pressure: bool = False
