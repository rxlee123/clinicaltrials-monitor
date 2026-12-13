import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.main import publish
from src.trials import matches, normalize, params, search, validate


def study(number=1):
    return {'protocolSection': {
        'identificationModule': {'nctId': f'NCT{number:08d}'},
        'statusModule': {'overallStatus': 'RECRUITING', 'lastUpdatePostDateStruct': {'date': '2025-02-01'}},
        'designModule': {'phases': ['PHASE2'], 'enrollmentInfo': {'count': 0}},
        'contactsLocationsModule': {'locations': [{'country': 'France'}, None, {'country': 'France'}]},
        'eligibilityModule': {'healthyVolunteers': False},
        'armsInterventionsModule': {'interventions': [None, {'name': 'A', 'type': 'DRUG'}]},
    }}


def test_defaults():
    assert params(validate(None)) == {'filter.overallStatus': 'RECRUITING', 'pageSize': 25,
                                      'sort': 'LastUpdatePostDate:desc'}


@pytest.mark.parametrize('key,value', [
    ('maxResults', v) for v in [0, 501, -5, 1.5, False, '5', None]
] + [('statuses', []), ('statuses', 'COMPLETED'), ('statuses', ['UNKNOWN']), ('phases', ['II']),
     ('phases', None), ('country', '"'), ('query', {}), ('sponsor', 1), ('intervention', []),
     ('condition', False), ('updatedAfter', '20250201'), ('updatedAfter', '2025-02-29')])
def test_invalid(key, value):
    with pytest.raises(ValueError):
        validate({key: value})


@pytest.mark.parametrize('key,field', [('condition', 'cond'), ('intervention', 'intr'), ('sponsor', 'lead'), ('query', 'term')])
def test_terms(key, field):
    assert params(validate({key: ' A B '}))['query.' + field] == 'A B'


def test_filters():
    query = params(validate(dict(phases=['PHASE2', 'PHASE3'], country='United States', updatedAfter='2024-01-01',
                                 statuses=['RECRUITING', 'COMPLETED'], maxResults=500)))
    assert query['filter.advanced'] == ('(AREA[Phase]PHASE2 OR AREA[Phase]PHASE3) AND AREA[LocationCountry]"United States" '
                                        'AND AREA[LastUpdatePostDate]RANGE[2024-01-01, MAX]')
    assert query['filter.overallStatus'] == 'RECRUITING,COMPLETED'
    assert query['pageSize'] == 50


@pytest.mark.parametrize('raw,expected', [({'country': 'france'}, True), ({'country': 'UK'}, False),
    ({'phases': ['PHASE2', 'PHASE1']}, True), ({'phases': ['PHASE3']}, False), ({'statuses': ['COMPLETED']}, False),
    ({'updatedAfter': '2025-01-31'}, True), ({'updatedAfter': '2025-02-01'}, False), ({'updatedAfter': '2025-02-02'}, False)])
def test_match(raw, expected):
    assert matches(normalize(study()), validate(raw)) is expected


@pytest.mark.parametrize('bad', [None, [], 8, {}, 'x', {'protocolSection': []},
                                  {'protocolSection': {'identificationModule': {'nctId': 'invalid'}}}])
def test_bad_record(bad):
    assert normalize(bad) is None


def test_shape():
    row = normalize(study())
    fields = json.loads(Path('.actor/dataset_schema.json').read_text())['views']['studies']['transformation']['fields']
    assert set(row) == set(fields)
    assert row['countries'] == ['France'] and row['locationsCount'] == 2
    assert row['interventions'] == [{'name': 'A', 'type': 'DRUG'}]
    assert row['eligibilitySummary']['healthyVolunteers'] is False
    assert row['enrollmentCount'] == 0
    assert row['studyUrl'] == 'https://clinicaltrials.gov/study/NCT00000001'


@pytest.mark.parametrize('bad', [None, 123, [], 'invalid', {'enrollmentInfo': [], 'locations': 1, 'healthyVolunteers': 1}])
def test_bad_module(bad):
    data = study()
    for key in data['protocolSection']:
        if key != 'identificationModule':
            data['protocolSection'][key] = bad
    row = normalize(data)
    assert row['enrollmentCount'] is row['eligibilitySummary']['healthyVolunteers'] is None
    assert row['locationsCount'] == 0 and not row['phases']


@pytest.fixture
def pause(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, 'sleep', sleep)
    return sleep


def run(handler, **raw):
    return asyncio.run(search(raw, httpx.MockTransport(handler)))


def test_pagination(pause):
    def handler(request):
        assert 'ClinicalTrialsMonitor' in request.headers['User-Agent']
        if 'pageToken' not in request.url.params:
            return httpx.Response(200, json={'studies': [study(), None], 'nextPageToken': 'a+b='})
        assert request.url.params['pageToken'] == 'a+b='
        return httpx.Response(200, json={'studies': [study(), study(2), study(3)], 'nextPageToken': 'again'})
    assert [r['nctId'] for r in run(handler, maxResults=2)] == ['NCT00000001', 'NCT00000002']
    pause.assert_awaited_once()


def test_loop(pause):
    with pytest.raises(ValueError, match='Repeated'):
        run(lambda _: httpx.Response(200, json={'studies': [], 'nextPageToken': 'a'}))


@pytest.mark.parametrize('status', [429, 500, 502, 503, 504, None])
def test_retry(status, pause):
    def handler(request):
        if pause.await_count == 0:
            if status is None:
                raise httpx.ReadTimeout('timeout')
            return httpx.Response(status, headers={'Retry-After': '3'})
        return httpx.Response(200, json={'studies': []})
    assert run(handler) == []
    pause.assert_awaited_once_with(3 if status else 1)


@pytest.mark.parametrize('status,delays', [(400, []), (429, [1, 2, 4]), (503, [1, 2, 4])])
def test_failure(status, delays, pause):
    with pytest.raises(httpx.HTTPStatusError):
        run(lambda _: httpx.Response(status))
    assert [call.args[0] for call in pause.await_args_list] == delays


@pytest.mark.parametrize('home,model', [(False, 'PAY_PER_EVENT'), (True, None), (True, 'FREE')])
def test_unbilled(home, model):
    actor = Mock(push_data=AsyncMock(), charge=AsyncMock())
    actor.is_at_home.return_value = home
    actor.get_charging_manager().get_pricing_info().pricing_model = model
    rows = [normalize(study()), normalize(study(2))]
    assert asyncio.run(publish(actor, rows)) == 2
    actor.charge.assert_not_awaited()
    actor.push_data.assert_awaited_once_with(rows)


@pytest.mark.parametrize('charged,limit,total', [(0, False, 0), (1, True, 1), (1, False, 2)])
def test_ppe(charged, limit, total):
    actor = Mock(push_data=AsyncMock(), charge=AsyncMock())
    actor.is_at_home.return_value = True
    actor.get_charging_manager().get_pricing_info().pricing_model = 'PAY_PER_EVENT'
    actor.charge.return_value = SimpleNamespace(charged_count=charged, event_charge_limit_reached=limit)
    rows = [normalize(study()), normalize(study(2))]
    assert asyncio.run(publish(actor, rows)) == total
    assert [call.args[0] for call in actor.push_data.await_args_list] == rows[:total]
    actor.charge.assert_any_await('study-found', count=1, idempotency_key='study-NCT00000001')
    assert actor.charge.await_count == max(1, total)
