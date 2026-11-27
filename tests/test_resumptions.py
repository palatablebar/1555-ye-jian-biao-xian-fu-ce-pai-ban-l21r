from dataclasses import replace

import pytest

from linebeads.night_accuracy.contracts import Assessment
from linebeads.resumptions.contracts import (
    DRY_SURFACE_LIMIT,
    RISK_CUTOFF,
    ResumptionRequest,
    WetReport,
)
from linebeads.resumptions.service import (
    apply_wet_reports,
    evaluate_requests,
    inspect_surface,
    parse_resumption_payload,
    parse_wet_payload,
    reopen_ledger,
    resumption_evidence,
)


def make_assessment(prediction, key, wet, upper, *, cohort='甲区', missing=(), uncertain=False, traffic=30):
    """按干面与校准区间构造当班评估，复刻流水线 Assessment 形状。"""
    values = (250.0, 200.0, float(wet), float(traffic), 300.0, 20.0)
    raw = replace(prediction, key=key, cohort=cohort, input_values=values, missing=tuple(missing))
    return Assessment(raw, 15.0, None if upper is None else max(0.0, upper - 4.0), upper, uncertain)


@pytest.fixture
def checked(prediction):
    def build(spec):
        return [make_assessment(prediction, *args, **kwargs) for args, kwargs in spec]
    return build


def seg(key, wet, upper, **kwargs):
    return (key, wet, upper), kwargs


def test_dry_segment_and_dry_access_issue_permit(checked):
    assessments = checked([seg('SEG', 10, 20.0), seg('ACC', 12, 22.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    permit = ledger.permits[0]
    assert permit.state == '已签发' and permit.reason == 'DRY_SURFACE_CLEARED'
    assert permit.segment_upper == 20.0 and permit.access_upper == 22.0
    assert ledger.used == permit.cost and ledger.balance == 6 - permit.cost


def test_segment_decided_alone_not_blocked_by_whole_zone(checked):
    # 同区另有湿段，不影响已转干路段逐段签发。
    assessments = checked([seg('SEG', 8, 18.0, cohort='同区'), seg('ACC', 9, 19.0, cohort='同区'),
                           seg('WET', 60, 30.0, cohort='同区')])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].state == '已签发'


def test_wet_segment_without_dry_reading_is_denied(checked):
    assessments = checked([seg('SEG', DRY_SURFACE_LIMIT + 1, 10.0), seg('ACC', 5, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].state == '未签发'
    assert ledger.permits[0].reason == 'SURFACE_NOT_DRY'
    assert ledger.used == 0 and ledger.balance == 6


def test_missing_wet_measurement_counts_as_no_dry_reading(checked):
    assessments = checked([seg('SEG', 0, 10.0, missing=('wet_pct',)), seg('ACC', 5, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'MISSING_DRY_READING'


def test_wet_access_road_blocks_segment_even_when_segment_is_dry(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 40, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'ACCESS_SURFACE_NOT_DRY'
    assert ledger.permits[0].state == '未签发'


def test_access_missing_dry_reading_uses_dedicated_code(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 0, 10.0, missing=('wet_pct',))])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'ACCESS_MISSING_DRY_READING'


def test_upper_bound_at_disposal_line_is_rejected(checked):
    # 上界须严格低于处置线，等于也不行。
    assessments = checked([seg('SEG', 5, RISK_CUTOFF), seg('ACC', 5, 10.0)])
    assert inspect_surface('SEG', {a.raw.key: a for a in assessments}).reason == 'UPPER_ABOVE_DISPOSAL_LINE'
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'UPPER_ABOVE_DISPOSAL_LINE'


def test_access_upper_above_line_blocks_permit(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, RISK_CUTOFF + .1)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'ACCESS_UPPER_ABOVE_DISPOSAL_LINE'


def test_uncalibrated_interval_requires_review(checked):
    assessments = checked([seg('SEG', 5, None, uncertain=True), seg('ACC', 5, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'INTERVAL_UNDEFINED'


def test_unknown_segment_and_unknown_access_road(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('GHOST', 'ACC')], assessments, 6)
    assert ledger.permits[0].reason == 'UNKNOWN_SEGMENT'
    ledger2 = evaluate_requests([ResumptionRequest('SEG', 'GHOST-ACC')], assessments, 6)
    assert ledger2.permits[0].reason == 'UNKNOWN_ACCESS_ROAD'


def test_duplicate_segment_request_rejected(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, 10.0), seg('ACC2', 5, 10.0)])
    with pytest.raises(ValueError, match='重复'):
        evaluate_requests([ResumptionRequest('SEG', 'ACC'), ResumptionRequest('SEG', 'ACC2')],
                          assessments, 6)


def test_shared_access_road_cannot_back_two_requests(checked):
    assessments = checked([seg('SEG1', 5, 10.0), seg('SEG2', 6, 10.0), seg('ACC', 5, 10.0)])
    with pytest.raises(ValueError, match='进场路'):
        evaluate_requests([ResumptionRequest('SEG1', 'ACC'), ResumptionRequest('SEG2', 'ACC')],
                          assessments, 6)


def test_capacity_consumed_and_shortfall_denies_later_permit(checked):
    assessments = checked([seg('SEG1', 5, 10.0, traffic=40), seg('ACC1', 5, 10.0),
                           seg('SEG2', 6, 10.0, traffic=40), seg('ACC2', 6, 10.0)])
    # traffic>=38 => cost 2；额度 3 只能容纳一张，第二张余额不足。
    ledger = evaluate_requests([ResumptionRequest('SEG1', 'ACC1'), ResumptionRequest('SEG2', 'ACC2')],
                               assessments, 3)
    states = {p.key: (p.state, p.reason) for p in ledger.permits}
    assert states['SEG1'] == ('已签发', 'DRY_SURFACE_CLEARED')
    assert states['SEG2'] == ('未签发', 'RESUMPTION_SLOT_REACHED')
    assert ledger.used + ledger.balance == ledger.capacity == 3


def test_wet_report_only_withdraws_permits_via_that_road_and_returns_slot(checked):
    assessments = checked([seg('SEG1', 5, 10.0, traffic=40), seg('ACC1', 5, 10.0),
                           seg('SEG2', 6, 11.0, traffic=40), seg('ACC2', 6, 11.0)])
    requests = [ResumptionRequest('SEG1', 'ACC1'), ResumptionRequest('SEG2', 'ACC2')]
    ledger = evaluate_requests(requests, assessments, 8)
    assert ledger.used == 4
    updated = apply_wet_reports(ledger, [WetReport('ACC1')], assessments)
    by_key = {p.key: p for p in updated.permits}
    assert by_key['SEG1'].state == '已撤回' and by_key['SEG1'].reason == 'ACCESS_ROAD_REPORTED_WET'
    # 不经该进场路的许可保持有效。
    assert by_key['SEG2'].state == '已签发'
    # 撤回把相应工位退回，余额恢复。
    assert updated.used == 2 and updated.balance == 6
    assert updated.wet_access == frozenset({'ACC1'})


def test_original_permit_voucher_is_retained_for_audit(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, 10.0)])
    ledger = evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 6)
    original = next(p for p in ledger.permits if p.state == '已签发')
    updated = apply_wet_reports(ledger, [WetReport('ACC')], assessments)
    retained = updated.history
    assert len(retained) == 1 and retained[0] == original
    _, rows = resumption_evidence(updated)
    assert any(row['处置'] == '留查·已签发' and row['凭证'] == original.stamp for row in rows)


def test_reopen_ledger_does_not_charge_slot_twice_and_is_idempotent(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, 10.0)])
    requests = [ResumptionRequest('SEG', 'ACC')]
    ledger = evaluate_requests(requests, assessments, 6)
    withdrawn = apply_wet_reports(ledger, [WetReport('ACC')], assessments)
    rerun = reopen_ledger(withdrawn, requests, assessments)
    assert rerun == withdrawn
    assert rerun.used == withdrawn.used == 0
    assert len(rerun.history) == 1  # 不重复留查
    again = reopen_ledger(rerun, requests, assessments)
    assert again == rerun


def test_request_order_does_not_change_ledger(checked):
    assessments = checked([seg('SEG1', 5, 10.0), seg('ACC1', 5, 10.0),
                           seg('SEG2', 6, 11.0), seg('ACC2', 6, 11.0)])
    requests = [ResumptionRequest('SEG1', 'ACC1'), ResumptionRequest('SEG2', 'ACC2')]
    forward = evaluate_requests(requests, assessments, 8)
    backward = evaluate_requests(list(reversed(requests)), assessments, 8)
    assert forward == backward


def test_payload_parsers_validate_shape():
    parsed = parse_resumption_payload([{'key': ' A ', 'access_key': 'B'}])
    assert parsed == (ResumptionRequest('A', 'B'),)
    with pytest.raises(ValueError):
        parse_resumption_payload([{'key': 'A'}])
    with pytest.raises(ValueError):
        parse_resumption_payload('nope')
    with pytest.raises(ValueError):
        parse_resumption_payload([{'key': 'A', 'access_key': 'B', 'extra': 1}])
    assert parse_wet_payload([{'access_key': 'R'}]) == (WetReport('R'),)
    with pytest.raises(ValueError):
        parse_wet_payload([{'access_key': ''}])


def test_capacity_bounds_checked(checked):
    assessments = checked([seg('SEG', 5, 10.0), seg('ACC', 5, 10.0)])
    with pytest.raises(ValueError, match='复工工位'):
        evaluate_requests([ResumptionRequest('SEG', 'ACC')], assessments, 0)
    with pytest.raises(ValueError, match='复工工位'):
        evaluate_requests([], assessments, 61)
