"""Declarative, source-local business definitions. No SQL fragments in configuration."""
from dataclasses import dataclass
import json
import re

TITLE = '业务语义层'
AGGREGATES = {'sum': '求和', 'avg': '取平均值', 'count': '按主键计数', 'count_distinct': '去重计数'}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, '业务语义层存在重复的 JSON 键。')
        result[key] = value
    return result


def _keys(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(required).union(optional),
            '配置项缺失或有未知配置项，请核对模板。')


def _name(value):
    require(isinstance(value, str) and re.fullmatch(r'[\w\u4e00-\u9fff]{1,48}', value),
            '业务名称请使用中文、字母、数字或下划线，最多 48 字。')
    return value


def _column(columns, key):
    require(isinstance(key, str) and key in columns, '当前数据库中找不到该字段。')
    return columns[key]


def _affinity(declared):
    if re.search('INT', declared, re.I):
        return 'integer'
    if re.search('TEXT|CHAR|CLOB', declared, re.I):
        return 'text'
    if re.search('REAL|FLOAT|DOUBLE|NUMERIC|DECIMAL', declared, re.I):
        return 'number'
    return 'other'


@dataclass(frozen=True)
class Catalog:
    tables: dict
    relations: dict
    metrics: dict
    names: dict

    @classmethod
    def load(cls, fmt, body, profile):
        return cls.bind(*cls.parse(fmt, body), profile)

    @staticmethod
    def parse(fmt, body):
        require(fmt == 'json' and isinstance(body, str) and len(body) <= 24000,
                '业务语义层需使用 JSON 格式，最多 24000 字。')
        try:
            data = json.loads(body, object_pairs_hook=_unique)
        except (json.JSONDecodeError, RecursionError):
            raise ValueError('请检查业务语义层的 JSON 格式。') from None
        _keys(data, ('tables', 'relations', 'metrics'))
        tables, relations, metrics = data['tables'], data['relations'], data['metrics']
        require(isinstance(tables, dict) and tables and isinstance(metrics, dict) and metrics
                and isinstance(relations, list), '请配置业务表、关联列表及至少一个指标。')
        names = {}
        for name, metric in metrics.items():
            _keys(metric, ('table', 'aggregate'), ('year', 'dimensions', 'aliases', 'filters', 'field', 'subtract'))
            aliases = metric.get('aliases', [])
            require(isinstance(aliases, list), '别名必须是列表。')
            for alias in [name, *aliases]:
                require(len(_name(alias)) >= 2 and alias not in names, '指标名称或别名重复或过短。')
                names[alias] = name
        return data, names

    @classmethod
    def bind(cls, data, names, profile):
        tables, relations, metrics = data['tables'], data['relations'], data['metrics']
        actual = {t['name']: t for t in profile['tables']}
        columns = {}
        for table, spec in tables.items():
            _keys(spec, ('label', 'key', 'fields'))
            _name(spec['label'])
            require(table in actual and '.' not in table and actual[table]['primary_key'] == [spec['key']],
                    '请核对真实表名及单列主键。')
            columns[table] = {c['name']: _affinity(c['type']) for c in actual[table]['columns']}
            require(isinstance(spec['fields'], dict), '请填写字段含义。')
            for label, field in spec['fields'].items():
                _name(label)
                _keys(field, ('column', 'kind'), ('unit',))
                affinity = _column(columns[table], field['column'])
                kind = field['kind']
                require(kind in ('measure', 'dimension', 'identifier', 'year', 'date'), '未知的字段用途。')
                if kind == 'measure':
                    require(affinity in ('integer', 'number'), '度量字段需要数值类型。')
                    _name(field.get('unit'))
                else:
                    require('unit' not in field, '只有度量字段可配置单位。')
                if kind in ('year', 'date'):
                    require(affinity == 'text' or (kind == 'year' and affinity == 'integer'),
                            '年份使用整数或文本，日期使用 ISO 日期文本。')
        catalog = cls(tables, {}, metrics, names)
        for link in relations:
            _keys(link, ('parent', 'child', 'foreign_key', 'cardinality'))
            p, c, fk = link['parent'], link['child'], link['foreign_key']
            require(all(isinstance(t, str) and t in tables for t in (p, c)) and p != c
                    and (p, c) not in catalog.relations and (c, p) not in catalog.relations,
                    '每对业务表仅支持一条明确的关联。')
            pk = tables[p]['key']
            require(_column(columns[c], fk) == columns[p][pk] in ('integer', 'text'),
                    '关联字段应为相同类型的整数或文本。')
            require(any(k['to_table'] == p and k['from_columns'] == [fk] and k['to_columns'] == [pk]
                        for k in actual[c]['foreign_keys']), '配置的关联与数据库声明的外键不一致。')
            require(link['cardinality'] in ('one_to_many', 'one_to_one')
                    and (link['cardinality'] != 'one_to_one' or tables[c]['key'] == fk),
                    '一对一关系需使用子表主键作为外键，其他情况请声明一对多。')
            catalog.relations[p, c] = fk
        for metric in metrics.values():
            table, op = metric['table'], metric['aggregate']
            require(isinstance(op, str) and op in AGGREGATES, '不支持该聚合规则。')
            catalog._filters(metric, columns)
            if op == 'count':
                require('field' not in metric, '按主键计数不需要指定字段。')
            else:
                kinds = ('identifier', 'dimension') if op == 'count_distinct' else ('measure',)
                catalog.field(table, metric.get('field'), kinds)
            if 'year' in metric:
                catalog.field(table, metric['year'], ('year', 'date'))
            catalog.dimensions(metric)
            if 'subtract' in metric:
                sub = metric['subtract']
                _keys(sub, ('table', 'field'), ('filters',))
                catalog._filters(sub, columns)
                require(op == 'sum' and (table, sub['table']) in catalog.relations,
                        '扣减项必须从主表直接关联的子表汇总。')
                unit = catalog.field(sub['table'], sub['field'], ('measure',))['unit']
                require(unit == catalog.field(table, metric['field'])['unit'], '相减金额的单位不一致。')
        return catalog

    def field(self, table, label, kinds=()):
        entry = _column(self.tables[table]['fields'], label)
        require(not kinds or entry['kind'] in kinds, '字段用途与聚合规则不匹配。')
        return entry

    def _filters(self, spec, columns):
        table, filters = spec['table'], spec.get('filters', {})
        require(isinstance(table, str) and table in self.tables and isinstance(filters, dict),
                '请核对指标所属表和固定筛选条件。')
        for label, value in filters.items():
            field = self.field(table, label, ('dimension', 'identifier'))
            affinity = columns[table][field['column']]
            require((affinity == 'integer' and type(value) is int and -(2**63) <= value < 2**63)
                    or (affinity == 'text' and isinstance(value, str) and 0 < len(value) <= 80
                        and not re.search(r'[\x00-\x1f]', value)), '筛选值需与字段的整数或文本类型一致。')

    def dimensions(self, metric):
        base, refs = metric['table'], metric.get('dimensions', [])
        require(isinstance(refs, list), '分组维度必须是列表。')
        dims = {}
        for ref in refs:
            require(isinstance(ref, str), '维度需填写字段含义或表名.字段含义。')
            table, _, name = ref.rpartition('.')
            table = table or base
            require(name not in dims and (table == base or (table, base) in self.relations),
                    '维度名重复或来自多行子表，无法确定每条记录对应哪个维度。')
            dims[name] = (table, self.field(table, name, ('dimension',))['column'])
        return dims
