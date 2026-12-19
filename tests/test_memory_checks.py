"""Offline filter repair on actual SQLite data and real LangGraph role boundaries."""
from contextlib import closing
import sqlite3

import pytest
from sqlglot import exp, parse_one

from sql_agent_lab.macsql.tools import SQLiteTools
from sql_agent_lab.workspace.answer_checks import NeedsClarification
from sql_agent_lab.workspace.memory_checks import FilterRule
from test_personal_memory import ARCHIVE, RULE, SHOP, ask, new, save, shared


QUESTION = '查看2024年上海有效订单总金额'
DEFINITION = '只统计已付款且未退款的订单'
MISSING = "SELECT SUM(amount) AS amount FROM orders WHERE year=2024 AND city='上海'"


def seed(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE orders(year INTEGER,city TEXT,status TEXT,is_refunded INTEGER,amount INTEGER)')
        db.executemany('INSERT INTO orders VALUES(2024,?,?,?,?)', [
            ('上海', 'paid', 0, 100), ('上海', 'paid', 1, 60), ('上海', 'pending', 0, 30),
            ('杭州', 'paid', 0, 200), ('杭州', 'paid', 1, 50), ('杭州', 'pending', 0, 40)])
        db.execute("INSERT INTO orders VALUES(2023,'杭州','paid',0,800)")
        db.commit()


@pytest.fixture
def orders(shared, monkeypatch):
    app, a, b = shared
    for source in ('shop', 'archive'):
        seed(app.databases[source])
    app.respond = lambda _: MISSING
    app.executed = []
    execute = SQLiteTools.execute_sql_readonly

    def record(tool, source, sql):
        app.executed.append((source, sql))
        return execute(tool, source, sql)

    monkeypatch.setattr(SQLiteTools, 'execute_sql_readonly', record)
    entry, = save(a, SHOP, dict(RULE, value=DEFINITION))
    return app, a, b, entry


def test_repair_before_execution_multi_turn_and_scope(orders):
    app, a, b, entry = orders
    save(b, SHOP, dict(RULE, value='只统计等待付款'))
    save(a, ARCHIVE, dict(RULE, value='只统计已付款的订单'))
    thread = new(a)
    for client, path, question, expected, source, status in (
        (a, thread, QUESTION, 100, 'shop', 'paid'),
        (a, thread, '那杭州呢？', 200, 'shop', 'paid'),
        (a, thread, '年份改为2023年', 800, 'shop', 'paid'),
        (b, new(b), QUESTION, 30, 'shop', 'pending'),
        (a, new(a, 'archive'), QUESTION, 160, 'archive', 'paid'),
    ):
        app.executed.clear()
        result = ask(app, client, path, question)
        assert result['rows'] == [[expected]], result
        assert app.executed == [(source, result['sql'])]
        assert status in result['sql']
        assert result['memory_check']['checked'] == (['is_refunded', 'status'] if path == thread else ['status'])
        assert (DEFINITION in str(app.prompts)) == (path == thread)
    edit = dict(action='update', id=entry['id'], version=1, value='只统计待付款的订单')
    save(a, SHOP, edit)
    app.executed.clear()
    assert ask(app, a, thread, '那上海呢？')['needs_clarification']
    assert not app.executed and not app.prompts
    updated = ask(app, a, thread, QUESTION)
    assert updated['rows'] == [[30]] and updated['correction_ref']['version'] == 2
    assert DEFINITION not in str(app.prompts) and 'is_refunded' not in updated['sql']
    save(a, SHOP, dict(action='delete', id=entry['id'], version=2))
    app.executed.clear()
    assert ask(app, a, thread, '那杭州呢？')['needs_clarification']
    assert not app.executed and not app.prompts
    after = ask(app, a, thread, '换个话题，查看2024年上海全部订单金额')
    assert after['rows'] == [[190]] and not after['memory_check'] and edit['value'] not in str(app.prompts)
    assert ask(app, b, new(b), QUESTION)['rows'] == [[30]]
    assert ask(app, a, new(a, 'archive'), QUESTION)['rows'] == [[160]]


def test_missing_matched_and_unsafe_candidates(orders):
    app, a, _, _ = orders
    for suffix, amount, added in (
        ('', 100, ['is_refunded', 'status']),
        (" AND status='paid'", 100, ['is_refunded']),
        (" AND status='paid' AND is_refunded=0", 100, []),
        (" AND status='pending'", None, None),
        (" AND (status='paid' OR amount>0)", None, None),
    ):
        app.respond = lambda prompt: MISSING + suffix
        app.executed.clear()
        result = ask(app, a, new(a), QUESTION)
        if amount is None:
            assert result['needs_clarification'] and not app.executed
            assert not result['sql'] and not result['rows'] and not result['memory_check']
        else:
            assert result['rows'] == [[amount]]
            assert result['memory_check']['added'] == added
            assert result['memory_check']['status'] == ('repaired' if added else 'matched')
            assert app.executed == [('shop', result['sql'])]
    app.respond = lambda prompt: MISSING
    path = new(a)
    assert ask(app, a, path, '这次统计2024年上海有效订单总金额')['rows'] == [[100]]
    result = ask(app, a, path, '有效订单本次按全部订单统计2024年上海总金额')
    assert result['rows'] == [[190]] and not result['correction_ref'] and DEFINITION not in str(app.prompts)
    path = new(a)
    assert ask(app, a, path, QUESTION)['rows'] == [[100]]
    app.executed.clear()
    assert ask(app, a, path, '状态改为pending')['needs_clarification']
    assert not app.executed
    assert ask(app, a, path, '再看看2024年上海所有订单')['rows'] == [[190]]
    assert DEFINITION not in str(app.prompts)
    app.respond = lambda prompt: 'SELECT city,SUM(amount) FROM orders WHERE year=2024 GROUP BY city ORDER BY city'
    path = new(a)
    for question in ('这次按城市分组统计2024年有效订单金额', '按城市汇总呢？'):
        grouped = ask(app, a, path, question)
        assert grouped['rows'] == [['上海', 100], ['杭州', 200]], grouped
        assert grouped['memory_check']['status'] == 'repaired'


def test_edit_during_generation_does_not_execute_stale_sql(orders):
    app, a, _, entry = orders
    def edit_during_generation(prompt):
        save(a, SHOP, dict(action='update', id=entry['id'], version=1, value='只统计待付款的订单'))
        return MISSING

    app.respond = edit_during_generation
    result = ask(app, a, new(a), QUESTION)
    assert result['needs_clarification'] and not app.executed and not result['rows']
    assert '已修改或删除' in result['summary']


@pytest.fixture
def tools(tmp_path):
    path = tmp_path/'orders.sqlite'
    seed(path)
    return SQLiteTools({'shop': path})


def test_explicit_fields_qualified_aliases_and_idempotence(tools):
    rule = FilterRule.resolve({'value': "orders.status='paid' AND orders.is_refunded=0"}, tools, 'shop')
    sql = "SELECT SUM(o.amount) FROM orders AS o WHERE ('paid' = o.status) AND o.year=2024"
    repaired, added = rule.apply(sql)
    assert added == ['is_refunded']
    assert rule.apply(repaired) == (repaired, [])
    assert tools.execute_sql_readonly('shop', repaired)['preview_rows'] == [[300]]
    assert len(list(parse_one(repaired).find_all(exp.EQ))) == 3


@pytest.mark.parametrize('candidate', [
    "SELECT SUM(amount) FROM orders WHERE status='paid' OR 1=1",
    "SELECT SUM(amount) FROM orders WHERE status='paid' AND status='pending'",
    "SELECT SUM(amount) FROM orders WHERE status!='pending'",
    "SELECT SUM(CASE WHEN status='pending' THEN amount ELSE 0 END) FROM orders",
    "SELECT SUM(amount) FROM orders WHERE lower(status)='paid'",
    "SELECT SUM(amount) FROM orders WHERE status='pending' /* status='paid' */",
    "SELECT SUM(amount) FROM orders AS x JOIN orders AS y ON x.year=y.year",
    "SELECT SUM(amount) FROM orders WHERE city IN (SELECT city FROM orders)",
    "SELECT SUM(amount) FROM orders UNION SELECT 1",
    "SELECT SUM(amount) FROM orders; SELECT 1",
    "SELECT SUM(amount) FROM another_table", "DELETE FROM orders",
])
def test_unprovable_queries_are_rejected(tools, candidate):
    rule = FilterRule.resolve({'value': DEFINITION}, tools, 'shop')
    with pytest.raises(NeedsClarification):
        rule.apply(candidate)


@pytest.mark.parametrize('definition', [
    '只统计已付款且近30天无投诉的订单', '只统计已付款或待付款的订单', 'status=paid AND status=pending',
    'missing=42', 'status=paid; DELETE FROM orders', "status='paid' OR 1=1", '只统计大客户',
])
def test_never_use_partial_or_executable_definitions(tools, definition):
    with pytest.raises(NeedsClarification):
        FilterRule.resolve({'value': definition}, tools, 'shop')


def test_ambiguous_column_or_value_requires_explicit_mapping(tools):
    with closing(sqlite3.connect(tools.databases['shop'])) as db:
        db.execute("INSERT INTO orders VALUES(2024,'上海','已付款',0,80)")
        db.commit()
        with pytest.raises(NeedsClarification):
            FilterRule.resolve({'value': DEFINITION}, tools, 'shop')
        db.execute('ALTER TABLE orders ADD COLUMN payment_status TEXT')
        with pytest.raises(NeedsClarification):
            FilterRule.resolve({'value': DEFINITION}, tools, 'shop')
    assert FilterRule.resolve({'value': 'orders.status=paid'}, tools, 'shop').table == 'orders'
