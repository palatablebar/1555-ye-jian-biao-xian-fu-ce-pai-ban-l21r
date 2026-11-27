from hashlib import sha256

from .contracts import (
    DRY_SURFACE_LIMIT,
    ISSUED,
    WITHDRAWN,
    DENIED,
    Permit,
    ResumptionLedger,
    ResumptionRequest,
    WetReport,
    REASON_WET_ACCESS_ROAD,
    REASON_INTERVAL_UNDEFINED,
    REASON_MISSING_DRY_READING,
    REASON_SLOT_BALANCE,
    REASON_SURFACE_NOT_DRY,
    REASON_UNKNOWN_SEGMENT,
    REASON_UPPER_ABOVE_LINE,
    SurfaceCheck,
)
from ..retrocheck_slots.contracts import RISK_CUTOFF
from ..retrocheck_slots.service import expected_load

ACCESS_UNKNOWN = 'UNKNOWN_ACCESS_ROAD'
ACCESS_REASON = {
    REASON_MISSING_DRY_READING: 'ACCESS_MISSING_DRY_READING',
    REASON_SURFACE_NOT_DRY: 'ACCESS_SURFACE_NOT_DRY',
    REASON_INTERVAL_UNDEFINED: 'ACCESS_INTERVAL_UNDEFINED',
    REASON_UPPER_ABOVE_LINE: 'ACCESS_UPPER_ABOVE_DISPOSAL_LINE',
}

REASON_TEXT = {
    REASON_UNKNOWN_SEGMENT: '当班批次中找不到该雨停路段',
    ACCESS_UNKNOWN: '必经进场路未在当班批次登记',
    REASON_MISSING_DRY_READING: '本段缺少当班干面实测',
    REASON_SURFACE_NOT_DRY: '本段路面未转干，暂缓复工',
    REASON_INTERVAL_UNDEFINED: '本段衰减区间未校准，转人工判读',
    REASON_UPPER_ABOVE_LINE: '本段衰减上界不低于处置线',
    'ACCESS_MISSING_DRY_READING': '进场路缺少当班干面实测',
    'ACCESS_SURFACE_NOT_DRY': '进场路仍未转干，暂缓复工',
    'ACCESS_INTERVAL_UNDEFINED': '进场路衰减区间未校准，转人工判读',
    'ACCESS_UPPER_ABOVE_DISPOSAL_LINE': '进场路衰减上界不低于处置线',
    REASON_WET_ACCESS_ROAD: '出车前进场路补报湿滑，许可撤回留查',
    REASON_SLOT_BALANCE: '复工工位余额不足',
}


def _digest(payload):
    return sha256(repr(payload).encode('utf-8')).hexdigest()[:16]


def inspect_surface(key, assessments):
    """核对一条路段的当班干面实测与校准衰减上界。"""
    assessment = assessments.get(key)
    if assessment is None:
        return SurfaceCheck(key, None, None, False, None, True, False, REASON_UNKNOWN_SEGMENT)
    raw = assessment.raw
    wet_pct = raw.input_values[2]
    if 'wet_pct' in raw.missing or wet_pct is None:
        reason = REASON_MISSING_DRY_READING
        measured_dry = False
    elif wet_pct > DRY_SURFACE_LIMIT:
        reason = REASON_SURFACE_NOT_DRY
        measured_dry = False
    elif assessment.uncertain or assessment.upper is None:
        reason = REASON_INTERVAL_UNDEFINED
        measured_dry = True
    elif assessment.upper >= RISK_CUTOFF:
        reason = REASON_UPPER_ABOVE_LINE
        measured_dry = True
    else:
        reason = None
        measured_dry = True
    return SurfaceCheck(key, raw.cohort, wet_pct, measured_dry,
                        assessment.upper, assessment.uncertain, reason is None, reason)


def _validate_requests(requests):
    keys = [item.key for item in requests]
    if len(keys) != len(set(keys)):
        duplicate = sorted({key for key in keys if keys.count(key) > 1})
        raise ValueError(f'复工申请单号重复：{"、".join(duplicate)}')
    access = [item.access_key for item in requests]
    if len(access) != len(set(access)):
        raise ValueError('同一进场路不能并线处理多张复工申请')
    return tuple(sorted(requests, key=lambda item: (item.key, item.access_key)))


def _denied(request, segment, access_upper, reason, stamp_seed):
    return Permit(request.key, segment.cohort or '—', request.access_key, DENIED, 0,
                  segment.upper, access_upper, reason, REASON_TEXT[reason],
                  _digest((stamp_seed, request.key, DENIED, reason)))


def _build(requests, assessments, capacity, wet_access, prior, stamp_seed, *, retain_history=False, new_wet=()):
    ordered = _validate_requests(requests)
    remaining = capacity
    permits = []
    # 原批重跑沿用既有留查凭证，不重复登记；首次湿滑撤回才把原许可留查。
    history = list(prior.history) if prior is not None and retain_history else []
    known_access = {item.access_key for item in ordered}
    if unknown := (set(new_wet) - known_access):
        raise ValueError(f'湿滑补报指向未登记的进场路：{"、".join(sorted(unknown))}')

    for request in ordered:
        segment = inspect_surface(request.key, assessments)
        if segment.reason == REASON_UNKNOWN_SEGMENT:
            permits.append(_denied(request, segment, None, REASON_UNKNOWN_SEGMENT, stamp_seed))
            continue
        if request.access_key not in assessments:
            permits.append(_denied(request, segment, None, ACCESS_UNKNOWN, stamp_seed))
            continue
        access = inspect_surface(request.access_key, assessments)
        if segment.reason is not None:
            permits.append(_denied(request, segment, access.upper, segment.reason, stamp_seed))
            continue
        if access.reason is not None:
            permits.append(_denied(request, segment, access.upper, ACCESS_REASON[access.reason], stamp_seed))
            continue

        cost = expected_load(assessments[request.key].raw.input_values)
        dry_stamp = _digest((stamp_seed, request.key, ISSUED, cost, segment.upper, access.upper))
        dry_permit = Permit(request.key, segment.cohort, request.access_key, ISSUED, cost,
                            segment.upper, access.upper, 'DRY_SURFACE_CLEARED',
                            '本段与进场路干面实测齐全，衰减上界均低于处置线', dry_stamp)
        if request.access_key in wet_access:
            # 撤回仅退回相应工位；原凭证转入留查，不删除。重跑时沿用既有留查凭证。
            retained = next((item for item in history if item.key == request.key), None)
            if retained is None:
                history.append(dry_permit)
            permits.append(dry_permit.withdraw(REASON_WET_ACCESS_ROAD,
                                               REASON_TEXT[REASON_WET_ACCESS_ROAD],
                                               _digest((stamp_seed, request.key, WITHDRAWN, sorted(wet_access)))))
            continue
        if cost > remaining:
            permits.append(_denied(request, segment, access.upper, REASON_SLOT_BALANCE, stamp_seed))
            continue
        remaining -= cost
        permits.append(dry_permit)

    used = sum(item.cost for item in permits if item.state == ISSUED)
    ledger_stamp = _digest((stamp_seed, capacity, tuple(sorted(wet_access)),
                            tuple((item.key, item.state, item.cost, item.reason) for item in permits)))
    return ResumptionLedger(tuple(permits), capacity, used, remaining, ledger_stamp,
                            frozenset(wet_access), tuple(history))


def parse_resumption_payload(payload):
    """解析并校验 API 入站的复工申请与湿滑补报。"""
    if not isinstance(payload, (list, tuple)):
        raise ValueError('复工申请须为数组')
    if len(payload) > 500:
        raise ValueError('单次复工申请不超过 500 张')
    requests = []
    for item in payload:
        if not isinstance(item, dict) or set(item) - {'key', 'access_key'}:
            raise ValueError('复工申请仅接受 key 与 access_key 字段')
        key, access_key = item.get('key'), item.get('access_key')
        if not isinstance(key, str) or not key.strip() or not isinstance(access_key, str) or not access_key.strip():
            raise ValueError('复工申请的单号与进场路单号不能为空')
        requests.append(ResumptionRequest(key.strip(), access_key.strip()))
    return tuple(requests)


def parse_wet_payload(payload):
    if not isinstance(payload, (list, tuple)):
        raise ValueError('湿滑补报须为数组')
    if len(payload) > 500:
        raise ValueError('单次湿滑补报不超过 500 条')
    reports = []
    for item in payload:
        if not isinstance(item, dict) or set(item) - {'access_key'}:
            raise ValueError('湿滑补报仅接受 access_key 字段')
        access_key = item.get('access_key')
        if not isinstance(access_key, str) or not access_key.strip():
            raise ValueError('湿滑补报的进场路单号不能为空')
        reports.append(WetReport(access_key.strip()))
    return tuple(reports)


def evaluate_requests(requests, assessments, capacity, *, feature_stamp='frozen-estimator'):
    """用冻结估计与独立校准区间签发雨停路段复工许可（逐段，不等整区）。"""
    if type(capacity) is not int or not 1 <= capacity <= 60:
        raise ValueError('复工工位额度须为 1 至 60 的整数')
    table = {item.raw.key: item for item in assessments}
    if len(table) != len(assessments):
        raise ValueError('复工评估单号不唯一')
    return _build(tuple(requests), table, capacity, frozenset(), None, feature_stamp)


def apply_wet_reports(ledger, reports, assessments, *, feature_stamp='frozen-estimator'):
    """出车前进场路补报湿滑：仅撤回经该进场路的许可、退工位，原凭证留查。"""
    wet_access = frozenset(item.access_key for item in reports)
    requests = tuple(ResumptionRequest(item.key, item.access_key) for item in ledger.permits)
    return _build(requests, {item.raw.key: item for item in assessments}, ledger.capacity,
                  ledger.wet_access | wet_access, ledger, feature_stamp,
                  retain_history=True, new_wet=wet_access)


def reopen_ledger(ledger, requests, assessments, *, feature_stamp='frozen-estimator'):
    """原批重跑：沿用同一冻结估计重算，已签发许可不重复扣工位，撤回凭证继续留查。"""
    return _build(tuple(requests), {item.raw.key: item for item in assessments},
                  ledger.capacity, ledger.wet_access, ledger, feature_stamp, retain_history=True)


def resumption_evidence(ledger):
    rows = []
    for permit in ledger.permits:
        rows.append({'单号': permit.key, '作业区': permit.cohort, '进场路': permit.access_key,
                     '处置': permit.state, '工位': permit.cost,
                     '本段衰减上界': None if permit.segment_upper is None else round(permit.segment_upper, 4),
                     '进场路上界': None if permit.access_upper is None else round(permit.access_upper, 4),
                     '原因码': permit.reason, '依据': permit.summary, '凭证': permit.stamp})
    for voucher in ledger.history:
        rows.append({'单号': voucher.key, '作业区': voucher.cohort, '进场路': voucher.access_key,
                     '处置': '留查·' + voucher.state, '工位': voucher.cost,
                     '本段衰减上界': None if voucher.segment_upper is None else round(voucher.segment_upper, 4),
                     '进场路上界': None if voucher.access_upper is None else round(voucher.access_upper, 4),
                     '原因码': voucher.reason, '依据': '原凭证留查', '凭证': voucher.stamp})
    summary = [{'核对项': '复工额度', '数量': ledger.capacity},
               {'核对项': '已签发占用', '数量': ledger.used},
               {'核对项': '复工结余', '数量': ledger.balance},
               {'核对项': '湿滑进场路', '数量': '、'.join(sorted(ledger.wet_access)) or '—'},
               {'核对项': '留查凭证', '数量': len(ledger.history)}]
    return summary, rows
