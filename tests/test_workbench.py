import pytest
from linebeads.entry import app
from linebeads.pipeline import execute, open_fixture, preview

ROUTE = '/api/linebeads'


def test_preset_workbench_has_real_business_rows():
    output = app.test_client().get(ROUTE+'/overview').get_json()
    assert len(output['metrics']) == 5 and len(output['sections']) == 8
    assert len(output['rows']) >= 10
    assert output['model'] == 'RBF 局部反光衰减回归'


def test_scenario_reallocates_business_capacity():
    test_client = app.test_client()
    tight = test_client.post(ROUTE+'/run',json={'capacity':1}).get_json()
    wide = test_client.post(ROUTE+'/run',json={'capacity':60,'strategy':'focus'}).get_json()
    assert tight['feature_stamp'] == wide['feature_stamp']
    assert tight['rows'] != wide['rows']
    assert tight['run_id'] != wide['run_id']


def test_windows_refuse_bad_document():
    response = app.test_client().post(ROUTE+'/run',json={'records':[{}]})
    assert response.status_code == 422 and response.get_json()['code'] == 'INVALID_BATCH'


def test_exact_health_and_template_match():
    test_client = app.test_client()
    assert test_client.get('/health').get_json() == {'status':'ok','service':'linebeads'}
    assert '夜间标线复测排班' in test_client.get('/').get_data(as_text=True)
    assert test_client.get('/static/desk.js').status_code == 200


def test_entered_data_matches_preset_when_identical():
    result = app.test_client().post(ROUTE+'/run',json=open_fixture())
    assert result.status_code == 200
    assert result.get_json()['run_id'] == preview()['run_id']


def test_input_order_cannot_change_disposition():
    dataset = open_fixture()
    forward = execute(dataset['records'])
    backward = execute(list(reversed(dataset['records'])))
    assert forward['run_id'] == backward['run_id']
    assert forward['rows'] == backward['rows']


def test_changed_profile_fetches_matching_stage():
    web = app.test_client()
    run = web.post(ROUTE+'/run',json={'capacity':6, 'strategy':'focus'}).get_json()
    found = web.get(ROUTE+'/stages/'+run['sections'][6]['key']+'?capacity=6&strategy=focus')
    assert found.status_code == 200
    assert found.get_json() == {**run['sections'][6],'run_id':run['run_id']}


@pytest.mark.parametrize('capacity',[0,True,61,None,'8',3.5])
def test_capacity_type_check(capacity):
    response = app.test_client().post(ROUTE+'/run',json={'capacity':capacity})
    assert response.status_code == 422


def test_resumption_permit_uses_frozen_estimator_and_calibrated_interval():
    client = app.test_client()
    base = open_fixture()
    # LB-1269 为当班唯一干面（wet_pct=13）且校准上界低于处置线，可签发。
    reply = client.post(ROUTE+'/run', json={**base,
        'resumptions': [{'key': 'LB-1269', 'access_key': 'LB-1269'}],
        'resumption_capacity': 5}).get_json()
    ledger = reply['resumptions']
    issued = next(row for row in ledger['rows'] if row['单号'] == 'LB-1269')
    assert issued['处置'] == '已签发' and issued['原因码'] == 'DRY_SURFACE_CLEARED'
    assert issued['本段衰减上界'] < 25 and issued['进场路上界'] < 25
    assert ledger['used'] == issued['工位'] and ledger['balance'] == 5 - issued['工位']
    # 复工工位池独立，主派单额度与基线完全一致。
    assert reply['metrics'] == preview()['metrics']
    assert reply['feature_stamp'] == preview()['feature_stamp']
    assert reply['sections'][6]['resumption_title'] == '雨停路段复工许可'


def test_wet_report_withdraws_only_affected_permit_and_keeps_voucher():
    client = app.test_client()
    base = open_fixture()
    requests = [{'key': 'LB-1269', 'access_key': 'LB-1269'}]
    first = client.post(ROUTE+'/run', json={**base, 'resumptions': requests,
                                            'resumption_capacity': 5}).get_json()
    original_stamp = next(row for row in first['resumptions']['rows']
                          if row['单号'] == 'LB-1269')['凭证']
    second = client.post(ROUTE+'/run', json={**base, 'resumptions': requests,
                                             'wet_reports': [{'access_key': 'LB-1269'}],
                                             'resumption_capacity': 5}).get_json()
    rows = second['resumptions']['rows']
    withdrawn = next(row for row in rows if row['单号'] == 'LB-1269' and row['处置'] == '已撤回')
    assert withdrawn['原因码'] == 'ACCESS_ROAD_REPORTED_WET'
    # 原凭证留查，工位全额退回。
    assert any(row['处置'] == '留查·已签发' and row['凭证'] == original_stamp for row in rows)
    assert second['resumptions']['used'] == 0 and second['resumptions']['balance'] == 5
    assert second['resumptions']['retained_vouchers'] == 1


def test_original_batch_rerun_does_not_duplicate_slot_charge():
    client = app.test_client()
    base = open_fixture()
    body = {**base, 'resumptions': [{'key': 'LB-1269', 'access_key': 'LB-1269'}],
            'wet_reports': [{'access_key': 'LB-1269'}], 'resumption_capacity': 5}
    first = client.post(ROUTE+'/run', json=body).get_json()
    second = client.post(ROUTE+'/run', json=body).get_json()
    assert first['resumptions'] == second['resumptions']
    assert second['resumptions']['retained_vouchers'] == 1
    assert second['resumptions']['used'] == 0


def test_resumption_inputs_are_validated():
    client = app.test_client()
    base = open_fixture()
    bad_shape = client.post(ROUTE+'/run', json={**base, 'resumptions': [{'key': 'LB-1269'}]})
    bad_type = client.post(ROUTE+'/run', json={**base, 'resumptions': 'LB-1269'})
    bad_cap = client.post(ROUTE+'/run', json={**base, 'resumption_capacity': 99})
    without_records = client.post(ROUTE+'/run',
                                  json={'resumptions': [{'key': 'LB-1269', 'access_key': 'LB-1269'}]})
    assert all(resp.status_code == 422 for resp in (bad_shape, bad_type, bad_cap, without_records))
    assert bad_shape.get_json()['code'] == 'INVALID_BATCH'


def test_batch_without_resumptions_has_empty_ledger_and_unchanged_shape():
    report = preview()
    assert report['resumptions']['rows'] == [] and report['resumptions']['used'] == 0
    assert 'resumption_rows' not in report['sections'][6]
    assert len(report['sections']) == 8
