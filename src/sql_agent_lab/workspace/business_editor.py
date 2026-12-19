"""Local maintenance UI. Suggestions are drafts, never instructions or active metrics."""
from collections import Counter
import json
import re
import sqlite3

from sql_agent_lab.macsql.tools import SQLiteTools, ToolLimits, quote_identifier as quote
from .answer_checks import NeedsClarification
from .business_query import Plan, source_document
from .business_schema import Catalog, TITLE, _affinity, require
from .result_view import _cell


def _name(value, used):
    core = re.sub(r'[^\w]', '_', value)[:40] or '字段'
    result = core
    n = 1
    while result in used:
        n += 1
        result = core + str(n)
    return result


def _role(name):
    name = name.lower()
    for role, pattern in (
        ('退款单', 'refund|credit|退款|退货'), ('订阅账单', 'bill|subscription|invoice|账单|订阅'),
        ('维修工单', 'work_order|repair|工单|维修'), ('分部', 'branch|office|分部|门店'),
        ('销售单', 'order|ticket|sale|销售|订单')):
        if re.search(pattern, name):
            return role
    return ''


def _meaning(column, role, key):
    physical = column['name']
    name, kind = physical.lower(), _affinity(column['type'])
    if column['primary_key'] or key:
        return physical, 'identifier', None
    if re.fullmatch('year|yr|fiscal_year|年度|年份|财年', name) and kind in ('integer', 'text'):
        return '年度', 'year', None
    if re.search('date$|_on$|日期$', name) and kind == 'text':
        return ('入账日期' if 'bill' in name else '日期'), 'date', None
    if re.fullmatch('city|town|location|城市|市区', name):
        return '城市', 'dimension', None
    if name in ('region', 'district', '区域', '地区', '站点'):
        return '区域', 'dimension', None
    if name in ('stage', 'state', 'status', 'posted', 'payment_status', '处理结果', '状态', '付款状态', '退款状态'):
        return {'退款单': '退款状态', '订阅账单': '入账标记', '销售单': '结算状态'}.get(role, '状态'), 'dimension', None
    if name in ('account', 'account_id', 'subscriber', 'subscriber_id', '订户', '订户编号'):
        return '订户', 'identifier', None
    if name.endswith(('_id', '编号', '编码')):
        return physical, 'identifier', None
    if kind in ('integer', 'number'):
        if re.search('amount|total|gross|fee|price|金额|费用|价款|面值|^face$|^value$', name):
            return ({'退款单': '退款金额', '订阅账单': '账单金额', '销售单': '订单金额'}.get(role, '金额'),
                    'measure', '分' if 'cents' in name else '元')
        if re.search('用时|时长|耗时|duration|hours|minutes', name):
            return '耗时', 'measure', '分钟' if 'min' in name else '小时'
    return physical, 'dimension', None


def _links(profile, tables):
    links = []
    for fk in profile['relationships']:
        p, c = fk['to_table'], fk['from_table']
        if (p not in tables or c not in tables or p == c or len(fk['from_columns']) != 1
                or fk['to_columns'] != [tables[p]['key']]):
            continue
        column = fk['from_columns'][0]
        if (column not in tables[c]['types'] or tables[c]['types'][column] not in ('integer', 'text')
                or tables[c]['types'][column] != tables[p]['types'][tables[p]['key']]):
            continue
        links.append(dict(parent=p, child=c, foreign_key=column,
                          cardinality='one_to_one' if column == tables[c]['key'] else 'one_to_many'))
    return links


def _status(db, table, fields, role):
    # Test only a small vocabulary. Never return arbitrary strings from database rows.
    options = {'退款单': ('done', 'success', 'completed', 'succeeded', '成功', '退款成功'),
               '维修工单': ('closed', 'done', 'completed', '结案', '已完成'),
               '销售单': ('paid', '已支付', '已付款'), '订阅账单': ('paid', 'posted', '已入账')}
    candidates = [(k, f['column']) for k, f in fields.items()
                  if k in ('入账标记', '退款状态', '状态', '结算状态') and f['kind'] == 'dimension']
    if not candidates:
        return {}, False
    if not db or len(candidates) != 1 or role not in options:
        return {}, True
    label, col = candidates[0]
    codes = (1,) if col.lower() == 'posted' else options[role]
    try:
        sql = (f'SELECT DISTINCT {quote(col)} COLLATE BINARY FROM {quote(table)} WHERE '
               f'{quote(col)} COLLATE BINARY IN ({",".join("?" for _ in codes)}) LIMIT 2')
        hits = db.execute(sql, codes).fetchall()
    except sqlite3.Error:
        return {}, True
    if len(hits) != 1 or hits[0][0] not in codes:
        return {}, True
    return {label: hits[0][0]}, False


def suggest(profile, tools, source):
    tables, roles, warnings = {}, {}, []
    for raw in profile['tables']:
        name = raw['name']
        if len(raw['primary_key']) != 1 or '.' in name:
            warnings.append(f'{name} 未纳入。需要单列主键且表名不能包含句点。')
            continue
        fields = {}
        roles[name] = role = _role(name)
        keys = {k for fk in raw['foreign_keys'] for k in fk['from_columns']}
        for col in raw['columns']:
            label, kind, unit = _meaning(col, role, col['name'] in keys)
            fields[_name(label, fields)] = dict(column=col['name'], kind=kind, **({'unit': unit} if unit else {}))
        tables[name] = dict(key=raw['primary_key'][0], fields=fields, label=role or _name(name, {}),
                            types={c['name']: _affinity(c['type']) for c in raw['columns']})
    choices = _links(profile, tables)
    pairs = Counter(frozenset((l['parent'], l['child'])) for l in choices)
    links = [l for l in choices if pairs[frozenset((l['parent'], l['child']))] == 1]
    if len(links) != len(profile['relationships']):
        warnings.append('部分关联存在多个候选或键类型不匹配，未自动选用。请核对表关系。')
    types = {k: v.pop('types') for k, v in tables.items()}
    rules, unsafe = {}, set()
    with tools.connection(source, query=True, strict_identifiers=True) as db:
        for table, spec in tables.items():
            rules[table], unclear = _status(db, table, spec['fields'], roles[table])
            if unclear:
                unsafe.add(table)
                warnings.append(f'{table} 的状态含义不明确。请自行设置筛选条件，仅推荐全表计数。')
    metrics = {}

    def measures(table):
        return [k for k, f in tables[table]['fields'].items() if f['kind'] == 'measure']

    for table, spec in tables.items():
        fields, role = spec['fields'], roles[table]
        years = [k for k, f in fields.items() if f['kind'] in ('date', 'year')]
        base = dict(table=table, filters=rules[table], dimensions=[])
        if len(years) == 1:
            base['year'] = years[0]
        if len(years) > 1:
            warnings.append(f'{table} 有多个时间字段，请指定统计年份的依据。')
        for target in [table] + [l['parent'] for l in links if l['child'] == table]:
            for label in ('城市', '区域'):
                if (label in tables[target]['fields'] and tables[target]['fields'][label]['kind'] == 'dimension'
                        and not any(k.split('.')[-1] == label for k in base['dimensions'])):
                    base['dimensions'].append(label if table == target else target + '.' + label)

        def add(label, op, **kwargs):
            metrics[_name(label, metrics)] = dict(base, aggregate=op, **kwargs)

        amounts = measures(table)
        if role == '分部' and not amounts and any(l['parent'] == table for l in links):
            continue
        if role == '退款单' and any(l['child'] == table for l in links) and table not in unsafe:
            continue
        if len(amounts) == 1 and table not in unsafe:
            amount = amounts[0]
            children = [l['child'] for l in links if l['parent'] == table and roles[l['child']] == '退款单']
            if role == '销售单' and rules[table] and len(children) == 1:
                child = children[0]
                sub = measures(child)
                if (len(sub) == 1 and rules[child] and
                        fields[amount]['unit'] == tables[child]['fields'][sub[0]]['unit']):
                    add('净收入', 'sum', field=amount, aliases=['实收净额'],
                        subtract=dict(table=child, field=sub[0], filters=rules[child]))
            if amount == '耗时':
                add('平均维修时长' if role == '维修工单' else '平均耗时', 'avg', field=amount)
            elif role == '订阅账单' and rules[table]:
                add('净收入', 'sum', field=amount)
            elif not any(m['table'] == table for m in metrics.values()):
                add(spec['label'] + '金额合计', 'sum', field=amount)
        if role == '订阅账单' and '订户' in fields and rules[table]:
            add('付费订户数', 'count_distinct', field='订户')
        else:
            title = {'销售单': '成交笔数', '维修工单': '结案量'}.get(role) if rules[table] else None
            add(title or spec['label'] + '记录数', 'count')
    return dict(config=dict(tables=tables, relations=links, metrics=metrics), links=choices,
                types=types, warnings=warnings)


def _snapshot(app, source):
    profile = app.refresh_profile(source)
    try:
        doc = source_document(app, source)
    except NeedsClarification as exc:
        raise ValueError(str(exc)) from None
    revision = [source, profile['fingerprint'], doc['id'] if doc else None, doc['version'] if doc else None]
    return profile, doc, revision


def draft(app, source):
    profile, doc, revision = _snapshot(app, source)
    result = suggest(profile, SQLiteTools({source: app.databases[source]}), source)
    if doc:
        result['config'] = json.loads(doc['body'])
        result['warnings'] = []
    return dict(result, revision=revision, datasource_id=source, table_count=len(profile['tables']))


def apply_draft(app, source, payload):
    require(isinstance(payload, dict) and set(payload) <= {'config', 'revision', 'metric', 'year',
            'group', 'filters', 'action'} and payload.get('action') in ('preview', 'save'), '无效的业务指标操作。')
    profile, doc, revision = _snapshot(app, source)
    changed = '数据源、表结构或配置已变化。请关闭后重新打开业务指标。'
    require(revision == payload.get('revision'), changed)
    body = json.dumps(payload.get('config'), ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    catalog = Catalog.load('json', body, profile)
    if payload['action'] == 'save':
        write = dict(title=TITLE, format='json', body=body)
        if doc:
            saved = app.update_source_knowledge(source, doc['id'], dict(write, expected_version=doc['version']))
        else:
            saved = app.add_source_knowledge(source, write)
        return {'version': saved['version'], 'datasource_id': source}
    name, year = payload.get('metric'), payload.get('year') or None
    require(isinstance(name, str) and name in catalog.metrics, '请选择要试算的指标。')
    spec = catalog.metrics[name]
    require(year is None or ('year' in spec and isinstance(year, str) and re.fullmatch('[12][0-9]{3}', year)),
            '请核对年份字段并输入四位年份。')
    dims = catalog.dimensions(spec)
    group = payload.get('group') or None
    filters = payload.get('filters', {})
    require(group is None or (isinstance(group, str) and group in dims), '请选择有效的分组字段。')
    require(isinstance(filters, dict) and filters.keys() <= dims.keys() and all(
        isinstance(v, str) and re.fullmatch(r'[\w-]{1,48}', v) for v in filters.values()), '请核对维度及筛选值。')
    plan = Plan(catalog, dict(metric=name, year=year, group=group, filters=filters))
    tools = SQLiteTools({source: app.databases[source]}, ToolLimits(timeout_seconds=3, max_result_rows=1000))
    try:
        sql = plan.sql(tools, source)
    except NeedsClarification as exc:
        raise ValueError(str(exc)) from None
    require(tools.compile_sql_readonly(source, sql)['status'] == 'ok', '请核对字段和表关系。')
    result = tools.execute_sql_readonly(source, sql)
    require(result['status'] == 'ok', '试算未完成，请缩小范围或核对配置。')
    require(revision == _snapshot(app, source)[2], changed)
    return dict(datasource_id=source, sql=sql, basis=plan.describe(), columns=result['columns'],
                rows=[[_cell(v) for v in row] for row in result['preview_rows']], truncated=result['truncated'])
