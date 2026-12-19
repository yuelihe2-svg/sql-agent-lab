"""Resolve one scoped Chinese metric and compile its allowlisted operations to SQLite."""
from dataclasses import dataclass
import re
import sqlite3

from sql_agent_lab.macsql.tools import quote_identifier as q
from .answer_checks import NeedsClarification
from .business_schema import AGGREGATES, Catalog, TITLE
from .conversation_context import explicitly_starts_topic

CHANGED = '业务语义层或数据结构已变更，请按最新配置重新说明指标和筛选条件。'
_SCOPE = '无法确认指标的筛选范围，请指定一个已配置的指标、年份和维度值。'
_CHANGE = re.compile(r'^(?:那|改看|改成|改为|换成|换为|再按|按.+分组|取消分组|.{1,12}(?:改成|改为|换成))')


def _check(ok, message=_SCOPE):
    if not ok:
        raise NeedsClarification(message)


def source_document(app, source):
    rows = [r for r in app._workspace().list_knowledge_rows(source) if r['title'] == TITLE]
    _check(len(rows) <= 1, '业务语义层有多个版本，请在数据库介绍中保留一份。')
    if not rows:
        return None
    try:
        return app.get_source_knowledge(source, rows[0]['id'])
    except ValueError:
        raise NeedsClarification(CHANGED) from None


def _revision(doc, profile):
    return [doc['id'], doc['version'], doc['content_hash'], profile['fingerprint']]


def _literal(value):
    # The only value types allowed by the catalog are int and text.
    return str(value) if type(value) is int else "'" + value.replace("'", "''") + "'"


def _match_metric(text, names):
    # Longest name wins at the same position. Two distinct mentions need clarification.
    pattern = '|'.join(map(re.escape, sorted(names, key=len, reverse=True)))
    hits = list(re.finditer(pattern, text))
    _check(len(hits) <= 1, '一次请指定一个指标。你要查哪个？')
    return hits[0].group() if hits else None


def resolve(app, source, question, conversation_id, run_id):
    """Only the same conversation's immediately preceding successful state can be resumed."""
    text = re.sub(r'\s+', '', question).rstrip('。？?！!')
    previous = None
    reset = explicitly_starts_topic(text)
    if reset:
        text = re.sub(r'^(?:新问题|换个话题|换个问题|重新问)[，,:：]?', '', text)
    change = not reset and bool(_CHANGE.match(text))
    if change:
        pairs = app._workspace().recent_message_runs(conversation_id, exclude_run_id=run_id, limit=1)
        if pairs and pairs[0][1].datasource_id == source:
            last = app._run_summary(pairs[0][1])['result']
            previous = last.get('business_check')
            _check(not previous or last['complete'], '上次结果不完整，请重新说明指标和范围。')
    doc = source_document(app, source)
    if not doc:
        _check(not (change and previous), CHANGED)
        return None
    try:
        data, names = Catalog.parse(doc['format'], doc['body'])
        alias = _match_metric(text, names)
        if not alias and not (change and previous):
            return None
        profile = app.refresh_profile(source)
        catalog = Catalog.bind(data, names, profile)
    except ValueError:
        raise NeedsClarification(CHANGED) from None
    revision = _revision(doc, profile)
    if alias and not previous and re.match(r'^(?:改看|那|改成|改为|换成|换为)', text):
        raise NeedsClarification('当前没有可以沿用的业务指标，请重新说明指标和筛选条件。')
    inherit = change and previous is not None
    if inherit:
        _check(previous['revision'] == revision, CHANGED)
    name = catalog.names[alias] if alias else previous['metric']
    metric = catalog.metrics[name]
    dims = catalog.dimensions(metric)
    state = dict(metric=name, revision=revision, year=None, filters={}, group=None)
    if inherit:
        state.update(year=previous['year'], filters=dict(previous['filters']), group=previous['group'])
        old = catalog.metrics[previous['metric']]
        _check(old['table'] == metric['table'] and old.get('year') == metric.get('year')
               and all(dims.get(k) == catalog.dimensions(old)[k]
                       for k in [*state['filters'], state['group']] if k),
               '新指标的时间字段或维度与前一轮不同，请重新说明查询范围。')
    if alias:
        term = re.escape(alias)
        if re.fullmatch(rf'(?:请问)?(?:什么是{term}|{term}(?:怎么算|如何计算|怎么定义|是什么意思|的口径是什么))', text):
            return Plan(catalog, state, definition=True)
        text = text.replace(alias, '', 1)
    text = re.sub(r'^(?:请问|请|帮我)?(?:统计|计算|查询|查看|看看|改看|那)?(?:一下)?', '', text)
    text = re.sub(r'(?:是多少|有多少|多少|呢)$', '', text).strip('，,的')
    if text == '取消分组':
        state['group'] = None
        text = ''
    else:
        group = re.search(r'(?:再)?按([\w]+?)(?:分组|统计|汇总|$)', text)
        if group:
            _check(group[1] in dims, '该指标可用的分组维度为' + ('、'.join(dims) or '无') + '，请确认分组方式。')
            state['group'] = group[1]
            text = (text[:group.start()] + text[group.end():]).strip('，,的')
    years = re.findall(r'(?:年份)?(?:改为|改成|换成|换为)?([12][0-9]{3})年', text)
    if years:
        _check(len(years) == 1 and 'year' in metric, '请确认该指标按哪个年份字段统计，并指定一个年份。')
        state['year'] = years[0]
        text = re.sub(r'(?:年份)?(?:改为|改成|换成|换为)?[12][0-9]{3}年', '', text).strip('，,的')
    if text:
        key = next((k for k in sorted(dims, key=len, reverse=True) if text.startswith(k)), None)
        if key:
            text = text[len(key):]
        else:
            _check(len(dims) == 1)
            key = next(iter(dims))
        value = re.sub(r'^(?:改为|改成|换成|换为|为|是|=)', '', text)
        _check(re.fullmatch(r'[\w-]{1,48}', value))
        state['filters'][key] = value
    return Plan(catalog, state)


@dataclass
class Plan:
    catalog: Catalog
    state: dict
    definition: bool = False

    def ensure_current(self, app, source):
        doc = source_document(app, source)
        _check(doc and _revision(doc, app.refresh_profile(source)) == self.state['revision'], CHANGED)

    def describe(self):
        name = self.state['metric']
        spec = self.catalog.metrics[name]
        tables = self.catalog.tables

        def scope(item):
            filters = [f'{k}={v}' for k, v in item.get('filters', {}).items()]
            return tables[item['table']]['label'] + ('（' + '，'.join(filters) + '）' if filters else '')

        unit = ''
        if spec['aggregate'] in ('sum', 'avg'):
            unit = '，单位为' + self.catalog.field(spec['table'], spec['field'])['unit']
        parts = [f'「{name}」按{scope(spec)}的{spec.get("field", "记录")}{AGGREGATES[spec["aggregate"]]}{unit}']
        if sub := spec.get('subtract'):
            parts.append(f'按主键逐笔扣除{scope(sub)}的{sub["field"]}合计')
        if 'year' in spec:
            parts.append('时间字段为' + spec['year'] + (f'，取{self.state["year"]}年' if self.state['year'] else '，不限年份'))
        parts.extend(f'{k}={v}' for k, v in self.state['filters'].items())
        if self.state['group']:
            parts.append('按' + self.state['group'] + '分组')
        return '。'.join(parts) + '。'

    def sql(self, tools, source):
        try:
            with tools.connection(source, query=True, strict_identifiers=True) as db:
                return self._compile(db)
        except sqlite3.Error:
            raise NeedsClarification('无法核对业务数据，请检查关联字段和统计范围。') from None

    def _compile(self, db):
        cat, state = self.catalog, self.state
        name = state['metric']
        spec = cat.metrics[name]
        base, op = spec['table'], spec['aggregate']
        pk = q(cat.tables[base]['key'])
        dims = cat.dimensions(spec)

        def col(item, label, alias):
            return alias + '.' + q(cat.field(item['table'], label)['column'])

        def fixed(item, alias):
            return [f'{col(item, k, alias)} = {_literal(v)}' for k, v in item.get('filters', {}).items()]

        def where(parts):
            return ' WHERE ' + ' AND '.join(parts) if parts else ''

        def verify(relation, tests, errors):
            sql = 'SELECT 1 FROM ' + relation + where([*tests, '(' + ' OR '.join(errors) + ')']) + ' LIMIT 1'
            _check(not db.execute(sql).fetchone(), '存在缺失的关联、无效日期或异常数值，请先核对数据和统计范围。')

        relation = f'{q(base)} AS b'
        tests = fixed(spec, 'b')
        errors = [f'b.{pk} IS NULL']
        aliases = {base: 'b'}
        for key in dict.fromkeys([*state['filters'], state['group']]):
            if not key:
                continue
            table, column = dims[key]
            if table not in aliases:
                target = q(cat.tables[table]['key'])
                fk = q(cat.relations[table, base])
                alias = aliases[table] = 'd' + str(len(aliases))
                relation += f' LEFT JOIN {q(table)} AS {alias} ON {alias}.{target} = b.{fk}'
                errors.append(f'{alias}.{target} IS NULL')
            if key in state['filters']:
                value = state['filters'][key]
                _check(db.execute(f'SELECT 1 FROM {q(table)} WHERE {q(column)} = ? LIMIT 1', (value,)).fetchone(),
                       f'无法确认「{key}」对应的值，请提供该维度的单个有效值。')
                tests.append(f'{aliases[table]}.{q(column)} = {_literal(value)}')
        if state['year']:
            field = cat.field(base, spec['year'])
            y = col(spec, spec['year'], 'b')
            if field['kind'] == 'date':
                verify(relation, tests, [f"date({y}) IS NULL", f"date({y}) <> {y}"])
                y = f'substr({y}, 1, 4)'
            else:
                verify(relation, tests, [f"{y} IS NULL", f"CAST({y} AS TEXT) NOT GLOB '[12][0-9][0-9][0-9]'"])
            tests.append(f'{y} = {_literal(state["year"])}')

        if op == 'count':
            expr = 'COUNT(*)'
        else:
            value = col(spec, spec['field'], 'b')
            if op == 'count_distinct':
                errors.append(f'{value} IS NULL')
                expr = f'COUNT(DISTINCT {value})'
            else:
                errors.append(f"typeof({value}) NOT IN ('integer','real')")
                if sub := spec.get('subtract'):
                    table = sub['table']
                    child = q(table)
                    fk = q(cat.relations[base, table])
                    amount = col(sub, sub['field'], 's')
                    selected = fixed(sub, 's')
                    verify(f'{child} AS s', selected, [
                        f"typeof({amount}) NOT IN ('integer','real')", f'{amount} < 0',
                        f's.{q(cat.tables[table]["key"])} IS NULL',
                        f'NOT EXISTS (SELECT 1 FROM {q(base)} AS x WHERE x.{pk} = s.{fk})'])
                    # Both sides use the parent's real key. No raw child rows enter the outer aggregate.
                    relation += (f' LEFT JOIN (SELECT p.{pk} AS k, SUM({amount}) AS deduction'
                                 f' FROM {child} AS s JOIN {q(base)} AS p ON p.{pk} = s.{fk}'
                                 f'{where(selected)} GROUP BY p.{pk}) AS r ON b.{pk} = r.k')
                    value += ' - COALESCE(r.deduction, 0)'
                expr = f'{op.upper()}({value})'
        verify(relation, tests, errors)
        select = f'{expr} AS {q(name)}'
        suffix = ''
        if key := state['group']:
            table, column = dims[key]
            group = f'{aliases[table]}.{q(column)}'
            select = f'{group} AS {q(key)}, ' + select
            suffix = f' GROUP BY {group} ORDER BY {group}'
        return f'SELECT {select} FROM {relation}{where(tests)}{suffix}'
