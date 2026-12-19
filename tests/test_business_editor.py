"""Upload independent schemas, preview drafts, then compare with real chat execution."""
import base64
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from semantic_examples import RETAIL, SERVICE, SUBSCRIPTION
from test_conversations_api import build, client_for
from test_metric_definition import ask
from test_personal_memory import shared


@pytest.fixture
def editor(tmp_path, monkeypatch):
    app = build(tmp_path, monkeypatch)
    def forbidden(*a, **kw):
        pytest.fail("Preview and configured metrics must not initialize a model")
    monkeypatch.setattr("sql_agent_lab.macsql.live_ui.LocalOllamaModel", forbidden)
    with client_for(app) as client:
        yield app, client


def upload(client, ddl):
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript(ddl)
        body = base64.b64encode(db.serialize()).decode()
    result = client.post('/api/sources/upload', json={'name': '本地演练', 'data': body})
    assert result.is_success, result.text
    sid = result.json()['source']['id']
    path = '/api/sources/' + sid + '/business'
    draft = client.get(path)
    assert draft.is_success, draft.text
    return sid, path, draft.json()


def post(client, path, draft, action='preview', **scope):
    return client.post(path, json=dict(config=draft['config'], revision=draft['revision'], action=action, **scope))


@pytest.mark.parametrize('example,metric,key,place,expected,followup,next_answer', [
    (RETAIL, '净收入', '城市', '上海', 180, '那杭州呢？', 155),
    (SUBSCRIPTION, '净收入', '城市', '上海', 300, '那杭州呢？', 70),
    (SERVICE, '平均维修时长', '区域', '北区', 4, '那南区呢？', 9),
])
def test_upload_preview_confirm_followup(editor, example, metric, key, place, expected, followup, next_answer):
    app, client = editor
    sid, path, draft = upload(client, example[0])
    before = app.databases[sid].read_bytes()
    assert draft['config']['relations'] == example[1]['relations']
    assert set(draft['config']['metrics']) == set(example[1]['metrics'])
    preview = post(client, path, draft, metric=metric, year='2024', filters={key: place})
    assert preview.is_success, preview.text
    assert preview.json()['rows'] == [[expected]]
    assert not app.list_source_knowledge(sid)['knowledge'] and not app.list_conversations()['conversations']
    assert post(client, path, draft, 'save').json()['version'] == 1
    assert client.get(path).json()['config'] == draft['config']
    cid = app.create_conversation({'datasource_id': sid})['id']
    actual = ask(app, sid, f'统计2024年{place}{metric}', cid=cid)
    assert actual['rows'] == preview.json()['rows'] and actual['sql'] == preview.json()['sql']
    assert ask(app, sid, followup, cid=cid)['rows'] == [[next_answer]]
    assert app.databases[sid].read_bytes() == before


def test_edit_preview_and_conflicts(editor):
    app, client = editor
    sid, path, draft = upload(client, SUBSCRIPTION[0])
    preview = post(client, path, draft, metric='付费订户数', year='2024', group='城市')
    assert preview.json()['rows'] == [['上海', 2], ['杭州', 1]]
    assert post(client, path, draft, 'save').is_success
    previous = client.get(path).json()
    change = deepcopy(previous)
    net = change['config']['metrics'].pop('净收入')
    net.update(aggregate='avg', aliases=[])
    change['config']['metrics']['平均账单'] = net
    assert post(client, path, change, metric='平均账单', year='2024', filters={'城市': '上海'}).json()['rows'] == [[100]]
    assert client.get(path).json() == previous
    assert post(client, path, change, 'save').json()['version'] == 2
    assert post(client, path, previous, 'save').status_code == 400
    assert post(client, path, previous, metric='净收入').status_code == 400
    assert ask(app, sid, '统计2024年上海平均账单')['rows'] == [[100]]


def test_ambiguous_status_and_invalid_relationships(editor):
    app, client = editor
    sid, path, draft = upload(client, RETAIL[0] + "UPDATE credits SET state='success' WHERE seq=1;")
    assert '净收入' not in draft['config']['metrics'] and draft['warnings']
    _, other, missing = upload(client, RETAIL[0].replace(' REFERENCES tickets(ticket)', ''))
    assert not missing['links'] and '净收入' not in missing['config']['metrics']
    assert post(client, other, draft, 'save').status_code == 400
    assert not app.list_source_knowledge(sid)['knowledge']
    _, _, none = upload(client, 'CREATE TABLE x(v INT);')
    assert none['warnings'] and not none['config']['metrics']


def test_invalid_preview_and_schema_drift(editor):
    app, client = editor
    sid, path, draft = upload(client, RETAIL[0])
    for overrides in [dict(sql='SELECT 1'), dict(year='today'), dict(filters={'城市': '不存在'}),
                      dict(group='渠道'), dict(filters={'城市': '上海 OR 1'})]:
        assert post(client, path, draft, metric='净收入', **overrides).status_code == 400
    bad = deepcopy(draft)
    bad['config']['tables']['credits']['fields']['退款金额']['unit'] = '分'
    for action in ('preview', 'save'):
        assert post(client, path, bad, action, metric='净收入').status_code == 400
    with closing(sqlite3.connect(app.databases[sid])) as db:
        db.execute('ALTER TABLE tickets ADD COLUMN extra INTEGER')
    assert post(client, path, draft, 'save').status_code == 400
    assert not app.list_source_knowledge(sid)['knowledge']


def test_team_cannot_edit_or_preview(shared):
    _, a, b = shared
    for client in (a, b):
        path = '/api/sources/shop/business'
        assert client.get(path).status_code == 404
        for action in ('preview', 'save'):
            assert client.post(path, json={'action': action}).status_code == 404
