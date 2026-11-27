from dataclasses import dataclass, replace

# 干面对照单的干面阈值（与 retrocheck_slots.operating_ledger 保持一致）。
DRY_SURFACE_LIMIT = 20
# 处置线沿用工作台模型阈值：衰减上界须严格低于该线才允许复工。
from ..retrocheck_slots.contracts import RISK_CUTOFF  # noqa: E402,F401

# 复工许可结果状态。
ISSUED = '已签发'
WITHDRAWN = '已撤回'
DENIED = '未签发'

# 未签发原因码。
REASON_UNKNOWN_SEGMENT = 'UNKNOWN_SEGMENT'
REASON_MISSING_DRY_READING = 'MISSING_DRY_READING'
REASON_SURFACE_NOT_DRY = 'SURFACE_NOT_DRY'
REASON_INTERVAL_UNDEFINED = 'INTERVAL_UNDEFINED'
REASON_UPPER_ABOVE_LINE = 'UPPER_ABOVE_DISPOSAL_LINE'
REASON_WET_ACCESS_ROAD = 'ACCESS_ROAD_REPORTED_WET'
REASON_SLOT_BALANCE = 'RESUMPTION_SLOT_REACHED'


@dataclass(frozen=True, slots=True)
class ResumptionRequest:
    """一张雨停路段的复工申请；access_key 为必经进场路单号。"""

    key: str
    access_key: str


@dataclass(frozen=True, slots=True)
class WetReport:
    """出车前进场路补报的湿滑信息。"""

    access_key: str


@dataclass(frozen=True, slots=True)
class SurfaceCheck:
    """单条路段的当班干面实测与衰减上界核对结果。"""

    key: str
    cohort: str | None
    wet_pct: float | None
    measured_dry: bool
    upper: float | None
    uncertain: bool
    passes: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class Permit:
    """复工许可凭证；撤回不删除凭证，仅改写状态并留查。"""

    key: str
    cohort: str
    access_key: str
    state: str
    cost: int
    segment_upper: float | None
    access_upper: float | None
    reason: str
    summary: str
    stamp: str

    def withdraw(self, reason, summary, stamp):
        return replace(self, state=WITHDRAWN, reason=reason, summary=summary, stamp=stamp)


@dataclass(frozen=True, slots=True)
class ResumptionLedger:
    """一次复工批处理的完整台账，含历史留查凭证。"""

    permits: tuple[Permit, ...]
    capacity: int
    used: int
    balance: int
    stamp: str
    wet_access: frozenset[str] = frozenset()
    history: tuple[Permit, ...] = ()

    def __post_init__(self):
        active = sum(item.cost for item in self.permits if item.state == ISSUED)
        if active != self.used:
            raise ArithmeticError('复工在用工位与凭证不符')
        if self.used + self.balance != self.capacity:
            raise ArithmeticError('复工工位余额不平')
        if len({item.key for item in self.permits}) != len(self.permits):
            raise ValueError('复工凭证单号不唯一')
