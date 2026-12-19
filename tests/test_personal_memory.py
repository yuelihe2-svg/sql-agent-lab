"""Loopback only. Capture real role prompts while replacing inference with a script."""
from dataclasses import replace
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

import httpx
import pytest

from sql_agent_lab.macsql import live_ui
from sql_agent_lab.macsql.reference_baseline import ReferenceMacSQLAgent
from sql_agent_lab.macsql.reference_core import ModelReply
from sql_agent_lab.workspace import memory
from sql_agent_lab.workspace.backup import create_backup, restore_backup
from sql_agent_lab.workspace.conversation_context import build_conversation_context, fit_history_block
from test_conversations_api import build, client_for
from test_workspace_accounts import wait_idle


SHOP = '/api/sources/shop/memories'
ARCHIVE = '/api/sources/archive/memories'
RULE = dict(action='create', kind='correction', term='有效订单', value='只统计已付的订单甲')
PREF = dict(action='create', kind='preference', term='amount_decimals', value='2')


def new(client, source='shop'):
    return '/api/conversations/' + client.post('/api/conversations', json={'datasource_id': source}).json()['id']


def ask(app, client, path, text, **options):
    app.prompts.clear()
    response = client.post(path + '/messages', json={'question': text, **options})
    assert response.is_success, response.text
    wait_idle(app)
    return client.get(path).json()['runs'][-1]['result']


@pytest.fixture
def shared(tmp_path, monkeypatch):
    base = build(tmp_path, monkeypatch)
    config = tmp_path / 'accounts.json'
    tokens = ['alpha-' * 8, 'bravo-' * 8]
    config.write_text(json.dumps([
        dict(id=str(uuid4()), name=name, sources=['shop', 'archive'],
             token_sha256=sha256(token.encode()).hexdigest())
        for name, token in zip(('甲', '乙'), tokens)]), encoding='utf8')
    app = live_ui.Observatory(None, base.output, sources=tmp_path/'sources.json',
                              workspace_db=base.workspace_db, accounts_config=config)
    app.prompts = []

    def script(**kwargs):
        app.prompts.extend(kwargs['messages'])
        sql = 'SELECT n AS amount FROM numbers'
        if hasattr(app, 'respond'):
            sql = app.respond(str(kwargs['messages']))
        return ModelReply(chr(96)*3 + 'sql\n' + sql + '\n' + chr(96)*3, 1, 1, simulated=True)

    def factory(models, *, config):
        return ReferenceMacSQLAgent(models, config=replace(config, model=script))

    monkeypatch.setattr(live_ui, 'ReferenceMacSQLAgent', factory)
    with client_for(app) as a, httpx.Client(base_url=a.base_url, trust_env=False) as b:
        assert a.get(SHOP).status_code == 401
        for user, token in zip((a, b), tokens):
            assert user.post('/api/session', json={'token': token}).is_success
        yield app, a, b


def save(user, path, payload):
    response = user.post(path, json=payload)
    assert response.is_success, response.text
    return response.json()['memories']


def test_accounts_sources_versions_and_old_backup(shared, tmp_path):
    app, a, b = shared
    rule, = save(a, SHOP, RULE)
    stale_form = dict(PREF, scope=a.get(SHOP).json()['scope'])
    assert b.post(SHOP, json=stale_form).status_code == 409
    assert a.post(ARCHIVE, json=stale_form).status_code == 409
    assert a.post(SHOP, json=RULE).status_code == 409
    assert a.post(SHOP, json=dict(PREF, user_id='someone')).status_code == 400
    edit = dict(action='update', id=rule['id'], version=1, value='只统计已签收的订单甲')
    for user, path in ((b, SHOP), (a, ARCHIVE)):
        assert not user.get(path).json()['memories']
        assert user.post(path, json=edit).status_code == 404
        assert user.post(path, json=dict(edit, action='delete')).status_code == 404
        save(user, path, dict(RULE, value='另一个口径'))
    assert a.get(SHOP).json()['memories'] == [rule]
    backup = tmp_path / 'bundle'
    create_backup(app.workspace_db, app.output, backup, sources=tmp_path/'sources.json')
    updated, = save(a, SHOP, edit)
    assert updated['value'] == edit['value'] and updated['version'] == 2
    assert a.post(SHOP, json=edit).status_code == 409
    assert a.post(SHOP, json=dict(edit, action='delete')).status_code == 409
    assert not save(a, SHOP, dict(action='delete', id=rule['id'], version=2))
    recovered = tmp_path / 'recovered'
    restore_backup(backup, recovered, deletions_from=app.workspace_db)
    restored = live_ui.Observatory(None, recovered/'runs', sources=recovered/'sources.json',
                                   workspace_db=recovered/'workspace.sqlite', accounts_config=tmp_path/'accounts.json')
    with client_for(restored) as user:
        assert user.post('/api/session', json={'token': 'alpha-' * 8}).is_success
        assert not user.get(SHOP).json()['memories']
        assert user.get(ARCHIVE).json()['memories'][0]['value'] == '另一个口径'


def test_unverifiable_definition_keeps_personal_description_but_no_sql(shared):
    app, a, _ = shared
    save(a, SHOP, RULE)
    path = new(a)
    assert RULE['value'] in ask(app, a, path, '有效订单是什么意思？')['summary']
    result = ask(app, a, path, '查看有效订单的金额')
    assert result['needs_clarification'] and not result['sql'] and not result['rows']
    assert not app.prompts


def test_chinese_threads_and_prompt_isolation(shared):
    app, a, b = shared
    with closing(sqlite3.connect(app.databases['shop'])) as db:
        db.execute("ALTER TABLE numbers ADD COLUMN status TEXT DEFAULT 'paid'")
    rule, = save(a, SHOP, dict(RULE, value='numbers.status=paid'))
    save(a, SHOP, PREF)
    assert rule['value'] in ask(app, a, new(a), '有效订单是什么意思？')['summary']
    assert not app.prompts
    thread = new(a)
    first = ask(app, a, thread, '查看有效订单的金额')
    assert first['rows'] == [[42]] and first['display_amounts'] == {'0,0': '42.00'}
    assert any(rule['value'] in p['content'] and p['role'] == 'user' for p in app.prompts)
    assert not any(rule['value'] in p['content'] and p['role'] == 'system' for p in app.prompts)
    for i, q in enumerate(('继续查看，保留三位小数', '继续查一下金额', '再显示一次金额'), 2):
        result = ask(app, a, thread, q)
        assert result['topic_summary']['count'] == i, result
        assert result['display_amounts']['0,0'] == ('42.000' if i == 2 else '42.00')
        assert ('UNTRUSTED CONVERSATION SUMMARY' in str(app.prompts)) == (i >= 4)
    for user, source in ((a, 'archive'), (b, 'shop'), (b, 'archive')):
        result = ask(app, user, new(user, source), '查看有效订单的金额')
        assert app.prompts and rule['value'] not in str(app.prompts)
        assert result['rows'] == ([[42]] if source == 'shop' else [[7]])
        assert not result['display_amounts'] and not result['correction_ref']
        assert result['topic_summary']['count'] == 1
    result = ask(app, a, new(a), '查看有效订单的金额')
    assert result['topic_summary']['count'] == 1 and rule['value'] in str(app.prompts)
    override = ask(app, a, thread, '有效订单本次按全部订单计算金额')
    assert not override['correction_ref'] and 'SELECT n AS amount' not in str(app.prompts)
    assert rule['value'] not in str(app.prompts)
    ask(app, a, thread, '查看有效订单的金额')
    edit = dict(action='update', id=rule['id'], version=1, value='numbers.status=pending')
    save(a, SHOP, edit)
    assert edit['value'] in ask(app, a, new(a), '什么是有效订单？')['summary']
    updated = ask(app, a, thread, '查看有效订单的金额')
    assert edit['value'] in str(app.prompts) and updated['topic_summary']['count'] == 1
    assert updated['rows'] == [] and updated['correction_ref']['version'] == 2
    save(a, SHOP, dict(action='delete', id=rule['id'], version=2))
    deleted = ask(app, a, thread, '查看有效订单的金额')
    assert not deleted['correction_ref'] and deleted['topic_summary']['count'] == 1
    assert deleted['rows'] == [[42]] and not deleted['memory_check']
    assert edit['value'] not in str(app.prompts) and 'SELECT n AS amount' not in str(app.prompts)
    changed = ask(app, a, thread, '换个话题，查看数字')
    assert changed['topic_summary']['count'] == 1 and '有效订单' not in str(app.prompts)
    opt_out = ask(app, a, thread, '查看金额', use_conversation_context=False)
    assert not opt_out['display_amounts'] and not opt_out['topic_summary']


def test_shared_orders_distinct_definitions_and_summary_reset(shared):
    app, a, b = shared
    with closing(sqlite3.connect(app.databases['shop'])) as db:
        db.execute('CREATE TABLE orders(year INTEGER, city TEXT, status TEXT, amount INTEGER)')
        db.executemany('INSERT INTO orders VALUES (2024,?,?,?)', [
            ('上海', 'paid', 100), ('上海', 'pending', 300), ('杭州', 'paid', 200), ('杭州', 'pending', 400)])
        db.commit()
    save(a, SHOP, dict(RULE, value='只统计付款成功'))
    save(b, SHOP, dict(RULE, value='只统计等待付款'))
    save(a, SHOP, PREF)

    def respond(prompt):
        if '只统计付款成功' in prompt:
            status = 'paid'
        elif '只统计等待付款' in prompt:
            status = 'pending'
        else:
            return 'SELECT SUM(amount) AS amount FROM orders'
        return f"SELECT SUM(amount) AS amount FROM orders WHERE year=2024 AND city='上海' AND status='{status}'"

    app.respond = respond
    for client, expected, excluded in ((a, (100, 200), '只统计等待付款'), (b, (300, 400), '只统计付款成功')):
        path = new(client)
        first = ask(app, client, path, '查看2024年上海有效订单金额')
        assert first['rows'] == [[expected[0]]] and excluded not in str(app.prompts)
        changed = ask(app, client, path, '那杭州呢？')
        assert changed['rows'] == [[expected[1]]] and changed['topic_summary']['filters']['city'] == '杭州'
        assert changed['topic_summary']['count'] == 2 and excluded not in str(app.prompts)
        reset = ask(app, client, path, '清空本次对话摘要')
        assert reset['summary_reset'] and not app.prompts
        assert ask(app, client, path, '那上海呢？')['needs_clarification'] and not app.prompts
        after = ask(app, client, path, '换个话题，查看总金额')
        assert after['rows'] == [[1000]]
        # Schema samples from this shared table can legitimately include both cities.
        assert all('observed examples:' in line for message in app.prompts
                   for line in message['content'].splitlines() if '杭州' in line)
        assert 'UNTRUSTED CONVERSATION' not in str(app.prompts)
        assert 'UNTRUSTED PERSONAL' not in str(app.prompts)
        assert after['topic_summary']['count'] == 1
        assert bool(after['display_amounts']) == (client is a)


def test_conflicting_rules_require_clarification(shared):
    app, a, _ = shared
    save(a, SHOP, RULE)
    save(a, SHOP, dict(RULE, term='活跃客户', value='近三个月有购买'))
    for q in ('活跃客户的有效订单有多少', '查看金额，保留两位小数，保留三位小数'):
        result = ask(app, a, new(a), q)
        assert result['needs_clarification'] and not result['sql'] and not app.prompts


def test_bounded_summary_and_amount_rendering():
    summary = memory.query_summary('SELECT SUM(amount) FROM orders WHERE year=2024 AND city=\'上海\'')
    for year in range(2000, 2036):
        summary = memory.query_summary(f"SELECT COUNT(*) FROM orders WHERE year={year} AND city='杭州'", summary)
    assert summary == dict(table='orders', count=37, initial='SUM(amount)', latest='COUNT(*)',
                           filters={'year': '2035', 'city': '杭州'})
    assert '上海' not in memory.summary_text(summary)
    assert not memory.query_summary('SELECT * FROM orders JOIN lines USING(id)', summary)
    assert not memory.query_summary("SELECT * FROM orders WHERE comment='私人文字'", summary)
    assert memory.query_summary('SELECT * FROM lines', summary)['count'] == 1
    context = build_conversation_context(conversation_id='c', datasource_id='s', question='那杭州呢？',
        history=[dict(conversation_id='c', datasource_id='s', role='user', state='completed',
                      body='查看金额', sql='SELECT amount FROM orders')])
    limit = context['budget']['history_bytes']
    assert limit > 0
    note = memory.summary_text(summary)
    assert fit_history_block(context['turns'], 5000, history_limit=limit, summary=note) == context['history_block']
    assert not fit_history_block(context['turns'], 800, history_limit=80, summary=note)
    assert '本话题已查询' in fit_history_block(context['turns'], 5000, summary=note)
    assert memory.display_amounts(['amount', 'amount_ratio', '金额占比', '总金额'],
                                  [[1.005, .99, 1.01, None]], 2) == {'0,0': '1.01'}
