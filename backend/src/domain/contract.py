"""Input contract for 风洞导流片流态识别."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-wind-vane-regimes'
TITLE = '风洞导流片流态识别'
METHOD = '近邻图谱聚类'
TEAM = '筠洲科教风洞模型工房'
WORKFLOW = '模型装入低速风洞后记录导流片升角和两处压力系数。线性分段会混合互相嵌套的非线性流态。'
DOWNSTREAM = '向模型装调岗交接图连通证据、代表压力点与弱连接测点。'
RESOURCE = 'vane-sweeps'
SAMPLE_FILE = 'tunnel-vane-V11.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'flow_mode'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    lead_cp: float = Field(ge=-2, le=2)
    trail_cp: float = Field(ge=-2, le=2)
    incidence_deg: float = Field(ge=-18, le=18)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    neighbors: int = Field(8, ge=5, le=15)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
