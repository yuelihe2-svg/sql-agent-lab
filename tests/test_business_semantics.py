"""Business definitions exercised through workspace HTTP and the real SQLite read path."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from semantic_examples import RETAIL, SUBSCRIPTION, SERVICE, install, payload
from test_personal_memory import ask, new, shared, save, SHOP, RULE
from sql_agent_lab.macsql.tools import SQLiteTools
from sql_agent_lab.workspace.business_schema import Catalog
from sql_agent_lab.workspace.profile import extract_profile


@pytest.mark.parametrize('example,turns', [
    (RETAIL, [
        ('统计2024年上海净收入', [[180]]), ('那杭州呢？', [[155]]), ('年份改为2023年', [[200]]),
        ('改看成交笔数', [[1]]), ('新问题，统计2024年实收净额', [[335]])]),
    (SUBSCRIPTION, [
        ('统计2024年上海净收入', [[300]]), ('那杭州呢？', [[70]]), ('年份改为2023年', [[90]]),
        ('统计2024年付费订户数', [[2]]), ('按城市分组', [['上海', 2], ['杭州', 1]]), ('取消分组', [[2]])]),
    (SERVICE, [
        ('统计2024年北区平均维修时长', [[4]]), ('那南区呢？', [[9]]), ('年份改为2023年', [[7]]),
        ('统计2024年结案量', [[3]])]),
])
def test_metric_turns(shared, example, turns):
    app, a, _ = shared
    install(app, 'shop', example)
    path = new(a)
    before = app.databases['shop'].read_bytes()
    for text, expected in turns:
        answer = ask(app, a, path, text)
        assert answer['rows'] == expected, answer
        assert answer['business_check']['metric'] in answer['summary']
        assert answer['business_check']['revision'][1] == 1
        assert answer['complete'] and not app.prompts
    assert before == app.databases['shop'].read_bytes()


def test_conflicts_and_account_isolation(shared):
    app, a, b = shared
    install(app, 'shop', RETAIL)
    install(app, 'archive', SUBSCRIPTION)
    path = new(a)
    assert ask(app, a, path, '统计2024年上海净收入')['rows'] == [[180]]
    for user, src in ((b, 'shop'), (a, 'shop'), (a, 'archive')):
        assert ask(app, user, new(user, src), '那杭州呢？')['needs_clarification']
        assert ask(app, user, new(user, src), '那净收入呢？')['needs_clarification']
    assert ask(app, a, new(a, 'archive'), '统计2024年上海净收入')['rows'] == [[300]]
    save(a, SHOP, dict(RULE, term='净收入', value='只统计结算完成的账单'))
    assert ask(app, a, path, '那杭州呢？')['needs_clarification']
    assert ask(app, a, new(a), '统计2024年上海净收入')['needs_clarification']
    assert ask(app, b, new(b), '统计2024年上海净收入')['rows'] == [[180]]
    assert b.post('/api/sources/shop/knowledge', json=payload(RETAIL[1])).status_code == 404


def test_edit_delete_and_same_named_replacement(shared):
    app, a, _ = shared
    doc = install(app, 'shop', RETAIL)
    with pytest.raises(ValueError, match='已有'):
        app.add_source_knowledge('shop', payload(RETAIL[1]))
    path = new(a)
    text = '统计2024年上海净收入'
    assert ask(app, a, path, text)['rows'] == [[180]]
    config = deepcopy(RETAIL[1])
    del config['metrics']['净收入']['subtract']
    app.update_source_knowledge('shop', doc['id'], dict(payload(config), expected_version=1))
    assert ask(app, a, path, '那杭州呢？')['needs_clarification']
    edited = ask(app, a, path, text)
    assert edited['rows'] == [[200]] and edited['business_check']['revision'][1] == 2
    app.delete_source_knowledge('shop', doc['id'])
    assert ask(app, a, path, '年份改为2023年')['needs_clarification']
    doc = app.add_source_knowledge('shop', payload(RETAIL[1]))
    assert ask(app, a, path, text)['rows'] == [[180]]
    app.delete_source_knowledge('shop', doc['id'])
    app.add_source_knowledge('shop', payload(config))
    assert ask(app, a, path, '那杭州呢？')['needs_clarification']
    assert not app.prompts


def test_concurrent_change_drops_answer(shared, monkeypatch):
    app, a, _ = shared
    doc = install(app, 'shop', RETAIL)
    original = SQLiteTools.execute_sql_readonly

    def changed(tools, source, sql):
        feedback = original(tools, source, sql)
        app.delete_source_knowledge('shop', doc['id'])
        return feedback

    monkeypatch.setattr(SQLiteTools, 'execute_sql_readonly', changed)
    result = ask(app, a, new(a), '统计2024年净收入')
    assert result['needs_clarification'] and not result['rows'] and not result['sql']


def test_invalid_request_does_not_execute_or_guess(shared, monkeypatch):
    app, a, _ = shared
    install(app, 'shop', RETAIL)
    def forbidden(*args, **kwargs):
        pytest.fail('unconfirmed metric must not reach SQL execution')
    monkeypatch.setattr(SQLiteTools, 'execute_sql_readonly', forbidden)
    for question in ('统计2024年上海净收入和成交笔数', '统计2024年按商品分类的净收入',
                     '统计2024年和2023年净收入', '统计2024年北区和南区净收入', '统计2024年不存在的城市净收入'):
        result = ask(app, a, new(a), question)
        assert result['needs_clarification'] and not result['sql'] and not app.prompts
    result = ask(app, a, new(a), '净收入怎么算？')
    assert '退款单' in result['summary'] and '元' in result['summary'] and not result['sql']


def test_other_topics_still_reach_workflow(shared):
    app, a, _ = shared
    install(app, 'shop', RETAIL)
    path = new(a)
    assert ask(app, a, path, '统计2024年上海净收入')['rows'] == [[180]]
    assert ask(app, a, path, '换个话题，查看数字')['rows'] == [[42]]
    assert app.prompts
    assert ask(app, a, path, '那杭州呢？')['needs_clarification']


@pytest.mark.parametrize('example,edit,question', [
    (RETAIL, 'UPDATE credits SET value = -1 WHERE seq=1', '统计2024年净收入'),
    (RETAIL, 'UPDATE credits SET ref = 101 WHERE seq=1', '统计2024年净收入'),
    (RETAIL, 'ALTER TABLE tickets RENAME COLUMN face TO face2', '统计2024年净收入'),
    (SUBSCRIPTION, "UPDATE bills SET billed_on='无' WHERE num='A'", '统计2024年净收入'),
    (SUBSCRIPTION, "UPDATE bills SET branch='q' WHERE num='A'", '统计2024年按城市分组的净收入'),
    (SUBSCRIPTION, "UPDATE bills SET account=NULL WHERE num='A'", '统计2024年付费订户数'),
    (SERVICE, "UPDATE 工单 SET 用时='未知' WHERE 流水号=1", '统计2024年平均维修时长'),
])
def test_invalid_data_or_schema(shared, example, edit, question):
    app, a, _ = shared
    install(app, 'shop', example)
    with closing(sqlite3.connect(app.databases['shop'])) as conn:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(edit)
        conn.commit()
    result = ask(app, a, new(a), question)
    assert result['needs_clarification'] and not result['rows'] and not app.prompts, result
    assert ask(app, a, new(a), '查看数字')['rows'] == [[42]]


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / 'shop.sqlite'
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(RETAIL[0])
    return extract_profile(path)


@pytest.mark.parametrize('mutate', [
    lambda c: c.update(sql='SELECT 1'),
    lambda c: c['tables']['tickets'].update(key='town'),
    lambda c: c['tables']['tickets']['fields']['票面金额'].update(column='face + 1'),
    lambda c: c['relations'][0].update(foreign_key='seq'),
    lambda c: c['relations'][0].update(cardinality='one_to_one'),
    lambda c: c['relations'].clear(),
    lambda c: c['tables']['credits']['fields']['退回金额'].update(unit='分'),
    lambda c: c['metrics']['净收入'].update(aliases=['成交笔数']),
    lambda c: c['metrics']['净收入'].update(aggregate='SUM(DISTINCT face)'),
    lambda c: c['metrics']['净收入'].update(field='城市'),
    lambda c: c['metrics']['净收入'].update(dimensions=['credits.退款状态']),
    lambda c: c['metrics']['净收入'].update(filters={'结算状态': True}),
    lambda c: c['metrics']['净收入'].update(filters={'结算状态': 1}),
])
def test_bad_config(profile, mutate):
    config = deepcopy(RETAIL[1])
    mutate(config)
    with pytest.raises(ValueError):
        Catalog.load('json', json.dumps(config), profile)


def test_duplicate_json_keys(profile):
    with pytest.raises(ValueError, match='重复'):
        Catalog.load('json', '{"tables":{}, "tables":{}}', profile)
