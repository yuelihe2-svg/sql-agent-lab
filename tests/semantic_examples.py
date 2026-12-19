"""Three independent SQLite layouts for local, deterministic business metric tests."""
from contextlib import closing
import json
import sqlite3


def field(column, kind='dimension', unit=None):
    return dict(column=column, kind=kind, **({'unit': unit} if unit else {}))


def payload(config):
    return dict(title='业务语义层', format='json', body=json.dumps(config, ensure_ascii=False))


def install(app, source, example):
    ddl, config = example
    with closing(sqlite3.connect(app.databases[source])) as conn:
        conn.executescript(ddl)
    return app.add_source_knowledge(source, payload(config))


RETAIL = ("""
CREATE TABLE tickets(ticket INTEGER PRIMARY KEY, yr INTEGER, town TEXT, stage TEXT, face INTEGER);
CREATE TABLE credits(seq INTEGER PRIMARY KEY, ref INTEGER REFERENCES tickets(ticket), state TEXT, value INTEGER);
INSERT INTO tickets VALUES (1,2024,'上海','paid',100),(2,2024,'上海','paid',100),
 (3,2024,'上海','void',500),(4,2024,'杭州','paid',180),(5,2023,'杭州','paid',210);
INSERT INTO credits VALUES (1,1,'done',10),(2,1,'done',10),(3,1,'held',50),
 (4,3,'done',15),(5,4,'done',25),(6,5,'done',10);
""", {
    'tables': {
        'tickets': {'label': '销售单', 'key': 'ticket', 'fields': {
            '年度': field('yr', 'year'), '城市': field('town'), '结算状态': field('stage'),
            '票面金额': field('face', 'measure', '元')}},
        'credits': {'label': '退款单', 'key': 'seq', 'fields': {
            '退款状态': field('state'), '退回金额': field('value', 'measure', '元')}}},
    'relations': [{'parent': 'tickets', 'child': 'credits', 'foreign_key': 'ref',
                   'cardinality': 'one_to_many'}],
    'metrics': {
        '净收入': {'aliases': ['实收净额'], 'table': 'tickets', 'aggregate': 'sum', 'field': '票面金额',
                'year': '年度', 'dimensions': ['城市'], 'filters': {'结算状态': 'paid'},
                'subtract': {'table': 'credits', 'field': '退回金额', 'filters': {'退款状态': 'done'}}},
        '成交笔数': {'table': 'tickets', 'aggregate': 'count', 'year': '年度', 'dimensions': ['城市'],
                 'filters': {'结算状态': 'paid'}}}
})


SUBSCRIPTION = ("""
CREATE TABLE branches(code TEXT PRIMARY KEY, location TEXT);
CREATE TABLE bills(num TEXT PRIMARY KEY, branch TEXT REFERENCES branches(code),
 billed_on TEXT, posted INTEGER, account TEXT, fee INTEGER);
INSERT INTO branches VALUES ('e','上海'),('s','杭州');
INSERT INTO bills VALUES ('A','e','2024-01-02',1,'x',120),('B','e','2024-02-09',1,'x',80),
 ('C','e','2024-05-01',1,'y',100),('D','e','2024-03-01',0,'z',700),
 ('E','s','2024-08-01',1,'x',70),('F','s','2023-03-01',1,'t',90);
""", {
    'tables': {
        'branches': {'label': '分部', 'key': 'code', 'fields': {'城市': field('location')}},
        'bills': {'label': '订阅账单', 'key': 'num', 'fields': {
            '入账日期': field('billed_on', 'date'), '入账标记': field('posted'),
            '订户': field('account', 'identifier'), '账单金额': field('fee', 'measure', '元')}}},
    'relations': [{'parent': 'branches', 'child': 'bills', 'foreign_key': 'branch',
                   'cardinality': 'one_to_many'}],
    'metrics': {
        '净收入': {'table': 'bills', 'aggregate': 'sum', 'field': '账单金额', 'year': '入账日期',
                'dimensions': ['branches.城市'], 'filters': {'入账标记': 1}},
        '付费订户数': {'table': 'bills', 'aggregate': 'count_distinct', 'field': '订户',
                  'year': '入账日期', 'dimensions': ['branches.城市'], 'filters': {'入账标记': 1}}}
})


SERVICE = ("""
CREATE TABLE 工单(流水号 INTEGER PRIMARY KEY, 财年 INTEGER, 站点 TEXT, 处理结果 TEXT, 用时 REAL);
INSERT INTO 工单 VALUES (1,2024,'北区','结案',2),(2,2024,'北区','结案',6),(3,2024,'北区','待处理',70),
 (4,2024,'南区','结案',9),(5,2023,'南区','结案',7);
""", {
    'tables': {'工单': {'label': '维修记录', 'key': '流水号', 'fields': {
        '年度': field('财年', 'year'), '区域': field('站点'), '状态': field('处理结果'),
        '耗时': field('用时', 'measure', '小时')}}},
    'relations': [],
    'metrics': {
        '平均维修时长': {'table': '工单', 'aggregate': 'avg', 'field': '耗时', 'year': '年度',
                    'dimensions': ['区域'], 'filters': {'状态': '结案'}},
        '结案量': {'table': '工单', 'aggregate': 'count', 'year': '年度',
                'dimensions': ['区域'], 'filters': {'状态': '结案'}}}
})
