"""Offline order-grain acceptance. No downloaded data or model requests."""
from contextlib import closing
import sqlite3

import pytest

from sql_agent_lab.macsql.tools import SQLiteTools
from sql_agent_lab.workspace.answer_checks import NeedsClarification
from sql_agent_lab.workspace.order_aggregates import OrderAggregates
from test_personal_memory import ask, new, save, shared, RULE, SHOP


DATA = """
CREATE TABLE orders(id INTEGER PRIMARY KEY, year INTEGER, city TEXT, status TEXT, amount INTEGER NOT NULL);
CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id),category TEXT, line_amount INTEGER NOT NULL);
CREATE TABLE refunds(id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id), status TEXT, amount INTEGER NOT NULL);
INSERT INTO orders VALUES (1,2024,'上海','paid',100),(2,2024,'上海','paid',100),(3,2024,'上海','paid',50),
(4,2024,'杭州','paid',180),(5,2023,'杭州','paid',220);
INSERT INTO order_items VALUES (1,1,'书',35),(2,1,'书',45),(3,1,'礼品',20),(4,2,'书',100),(5,4,'礼品',80),(6,4,'礼品',100),(7,5,'书',220);
INSERT INTO refunds VALUES (1,1,'success',10),(2,1,'success',10),(3,1,'pending',70),(4,2,'failed',30),
(5,4,'success',20),(6,4,'success',5),(7,5,'success',20);
"""
DETAILS = " FROM orders o LEFT JOIN order_items i ON i.order_id=o.id"
BOTH = DETAILS + " LEFT JOIN refunds r ON r.order_id=o.id AND r.status='success'"
WHERE = " WHERE o.year=2024 AND o.city='上海'"
GROSS = 'SELECT SUM(o.amount)' + DETAILS + WHERE
NET = 'SELECT SUM(o.amount)-COALESCE(SUM(r.amount),0)' + BOTH + WHERE
GROSS_QUESTION = '统计2024年上海全部订单的销售额，不扣退款'
NET_QUESTION = '统计2024年上海全部订单的净销售额，只扣成功退款'


def seed(path, data=DATA):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(data)
    return SQLiteTools({'shop': path})


@pytest.fixture
def shop(tmp_path):
    return seed(tmp_path/'shop.sqlite')


@pytest.mark.parametrize('question,draft,wrong,expected', [
    (GROSS_QUESTION, GROSS, 450, 250),
    (GROSS_QUESTION, GROSS.replace('SUM(', 'SUM /* 订单金额 */ ('), 450, 250),
    (GROSS_QUESTION, GROSS.replace('SUM(o.amount)', 'SUM(DISTINCT o.amount)'), 150, 250),
    (GROSS_QUESTION, 'SELECT SUM(DISTINCT o.amount) FROM orders o' + WHERE, 150, 250),
    ('统计2024年上海全部订单的订单数', 'SELECT COUNT(*)' + DETAILS + WHERE, 5, 3),
    (NET_QUESTION, NET, 690, 230),
    (NET_QUESTION, NET.replace('SUM(r.amount)', 'SUM(DISTINCT r.amount)'), 740, 230),
    (NET_QUESTION, 'SELECT SUM(o.amount - COALESCE(r.amount,0))' + BOTH + WHERE, 690, 230),
    ('统计2024年上海全部订单的成功退款总额', 'SELECT SUM(r.amount)' + BOTH + WHERE, 60, 20),
])
def test_repair_with_sqlite_oracle(shop, question, draft, wrong, expected):
    guard = OrderAggregates(shop, 'shop', question)
    repaired = guard(draft)
    assert guard(repaired) == repaired
    assert shop.execute_sql_readonly('shop', draft)['preview_rows'] == [[wrong]]
    assert shop.execute_sql_readonly('shop', repaired)['preview_rows'] == [[expected]]
    assert 'SUM(DISTINCT' not in repaired


@pytest.mark.parametrize('question,draft', [
    (GROSS_QUESTION, GROSS.replace('i.order_id=o.id', 'i.id=o.id')),
    (GROSS_QUESTION, GROSS.replace('i.order_id=o.id', 'o.id=o.id')),
    (GROSS_QUESTION, GROSS + " AND i.category='书'"),
    (GROSS_QUESTION, 'SELECT SUM(o.amount)' + BOTH + WHERE + " AND r.status='success'"),
    (GROSS_QUESTION, GROSS + " OR i.category='书'"),
    (GROSS_QUESTION, GROSS + ' LIMIT 1'),
    (GROSS_QUESTION, GROSS.replace('2024', '2023')),
    (NET_QUESTION, NET.replace("r.status='success'", "r.status='failed'")),
    (NET_QUESTION, NET.replace('r.order_id=o.id', 'r.id=i.id')),
    ('统计2024年上海全部订单的净销售额', NET),
    (NET_QUESTION, 'SELECT SUM(amount) FROM refunds'),
    ('统计2024年上海全部订单的订单数和销售额', 'SELECT COUNT(*)' + DETAILS + WHERE),
    ('按商品分类统计销售额', 'SELECT i.category,SUM(o.amount)' + DETAILS + ' GROUP BY i.category'),
    ('统计有退款的订单总金额', 'SELECT SUM(o.amount)' + BOTH),
    ('统计有成功退款的订单净销售额', 'SELECT SUM(o.amount)' + BOTH),
    ('统计2024年上海全部订单按退款发生时间计算的净销售额，只扣成功退款', NET),
])
def test_uncertain_scope_or_link_needs_clarification(shop, question, draft):
    with pytest.raises(NeedsClarification):
        OrderAggregates(shop, 'shop', question)(draft)


def test_amount_grain_by_category(shop):
    sql = 'SELECT i.category,SUM(i.line_amount)' + BOTH + ' GROUP BY i.category'
    guard = OrderAggregates(shop, 'shop', '按商品分类汇总明细金额')
    checked = guard(sql)
    assert shop.execute_sql_readonly('shop', checked)['preview_rows'] == [['书', 400], ['礼品', 200]]


def test_missing_city_on_an_order_join(shop):
    guard = OrderAggregates(shop, 'shop', '统计2024年上海订单销售额')
    checked = guard('SELECT SUM(o.amount)' + DETAILS)
    assert shop.execute_sql_readonly('shop', checked)['preview_rows'] == [[250]]


def test_refund_key_variants_map_to_one_parent(tmp_path):
    data = DATA.replace('refunds(id INTEGER PRIMARY KEY, order_id INTEGER',
                        'refunds(id INTEGER PRIMARY KEY, order_id TEXT')
    data += "UPDATE refunds SET order_id='01' WHERE id=2;"
    tools = seed(tmp_path/'mixed.sqlite', data)
    guard = OrderAggregates(tools, 'shop', NET_QUESTION)
    checked = guard(NET)
    assert tools.execute_sql_readonly('shop', checked)['preview_rows'] == [[230]]
    assert 'GROUP BY p.id' in checked


def test_ambiguous_numeric_child_of_text_keys_is_rejected(tmp_path):
    tools = seed(tmp_path/'mixed.sqlite', DATA.replace('orders(id INTEGER', 'orders(id TEXT'))
    with pytest.raises(NeedsClarification):
        OrderAggregates(tools, 'shop', NET_QUESTION)(NET)


@pytest.mark.parametrize('change', [
    lambda data: data.replace('REFERENCES orders(id)', ''),
    lambda data: data.replace("1,1,'success',10", "1,1,'success',-10"),
    lambda data: data.replace("1,1,'success',10", "1,1,'completed',10"),
    lambda data: data.replace('refunds(id INTEGER PRIMARY KEY', 'refunds(id INTEGER'),
    lambda data: data.replace("'paid',100", "'paid','待确认'"),
])
def test_no_guessing_refund_schema(tmp_path, change):
    tools = seed(tmp_path/'shop.sqlite', change(DATA))
    with pytest.raises(NeedsClarification):
        OrderAggregates(tools, 'shop', NET_QUESTION)(NET)


def test_aggregate_followups_and_execution_boundary(shared, monkeypatch):
    app, a, b = shared
    seed(app.databases['shop'])
    seed(app.databases['archive'], DATA.replace("'paid',100", "'paid',200"))
    executed = []
    original = SQLiteTools.execute_sql_readonly

    def record(tool, source, sql):
        executed.append((source, sql))
        return original(tool, source, sql)

    monkeypatch.setattr(SQLiteTools, 'execute_sql_readonly', record)
    app.respond = lambda _: NET
    path = new(a)
    for index, (question, answer) in enumerate(((NET_QUESTION, 230), ('那杭州呢？', 155),
                                                 ('年份改为2023年', 200))):
        executed.clear()
        result = ask(app, a, path, question)
        assert result['rows'] == [[answer]], result
        assert executed == [('shop', result['sql'])] and NET != result['sql']
        assert result['aggregate_check']['metric'] == 'net'
        if index:
            assert not app.prompts
    for user, source in ((b, 'shop'), (a, 'shop'), (a, 'archive')):
        assert ask(app, user, new(user, source), '那杭州呢？')['needs_clarification']
    assert ask(app, a, new(a, 'archive'), NET_QUESTION)['rows'] == [[430]]
    app.respond = lambda _: GROSS.replace('i.order_id=o.id', 'i.id=o.id')
    executed.clear()
    uncertain = ask(app, a, new(a), GROSS_QUESTION)
    assert uncertain['needs_clarification'] and not uncertain['rows'] and not uncertain['sql'] and not executed
    app.respond = lambda _: 'SELECT n FROM numbers'
    unrelated = ask(app, a, path, '换个话题，查看数字')
    assert unrelated['rows'] == [[42]] and not unrelated['aggregate_check']


def test_parent_memory_is_applied_before_refunds(shared):
    app, a, _ = shared
    seed(app.databases['shop'])
    with closing(sqlite3.connect(app.databases['shop'])) as db:
        db.execute("UPDATE orders SET status='pending' WHERE id=2")
        db.commit()
    entry, = save(a, SHOP, dict(RULE, value='只统计已付款的订单'))
    app.respond = lambda _: GROSS
    path = new(a)
    first = ask(app, a, path, '统计2024年上海有效订单的销售额，不扣退款')
    assert first['rows'] == [[150]] and first['memory_check']['added'] == ['status']
    changed = ask(app, a, path, '扣掉成功退款后呢？')
    assert changed['rows'] == [[130]] and changed['correction_ref']['id'] == entry['id']
    save(a, SHOP, dict(action='delete', id=entry['id'], version=1))
    assert ask(app, a, path, '那杭州呢？')['needs_clarification']


def test_successful_refund_followup_after_plain_order_sum(shared):
    app, a, _ = shared
    seed(app.databases['shop'])
    app.respond = lambda _: 'SELECT SUM(o.amount) FROM orders o' + WHERE
    path = new(a)
    assert ask(app, a, path, GROSS_QUESTION)['rows'] == [[250]]
    assert ask(app, a, path, '扣掉成功退款后呢？')['rows'] == [[230]]
    assert not app.prompts


def test_missing_refund_status_then_clarified(shared):
    app, a, _ = shared
    seed(app.databases['shop'])
    path = new(a)
    app.respond = lambda _: NET.replace(" AND r.status='success'", '')
    first = ask(app, a, path, '统计2024年上海全部订单的净销售额')
    assert first['needs_clarification'] and not first['rows']
    assert ask(app, a, path, '按订单范围，只扣成功退款')['rows'] == [[230]]


def test_clarify_category_amount_then_use_the_explicit_line_grain(shared):
    app, a, _ = shared
    seed(app.databases['shop'])
    path = new(a)
    app.respond = lambda _: 'SELECT i.category,SUM(o.amount)' + DETAILS + ' GROUP BY i.category'
    first = ask(app, a, path, '按商品分类统计销售额')
    assert first['needs_clarification'] and '分摊' in first['summary'] and not first['rows']
    app.respond = lambda _: 'SELECT i.category,SUM(i.line_amount)' + BOTH + ' GROUP BY i.category'
    clarified = ask(app, a, path, '按明细金额汇总')
    assert clarified['rows'] == [['书', 400], ['礼品', 200]] and 'refunds' not in clarified['sql']
