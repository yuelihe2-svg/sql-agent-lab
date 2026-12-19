"""Validate saved filter definitions against a single, scoped SQLite SELECT.

The definition language is intentionally smaller than SQL. Only complete,
unambiguous definitions can supply literal equality predicates.
"""
from dataclasses import dataclass
import re
import sqlite3
import unicodedata

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from .answer_checks import NeedsClarification
from .initial_query_checks import _column, _conjuncts, _unwrap
from ..macsql.tools import quote_identifier


_HELP = ('无法确认个人口径。请在“我的记忆”中明确表名、字段和取值，'
         '例如 orders.status=paid 且 orders.is_refunded=0，或说明本次按什么条件统计。')
_UNSAFE = '无法安全核对这条 SQL 的个人口径。请明确单表、统计指标和筛选条件。'
_CONFLICT = '筛选条件与已保存的个人口径冲突。请确认使用个人口径，或用“本次按…”说明新的条件。'
_STALE = '个人口径已修改或删除，请按最新口径重新提出完整问题。'
# No expressions, SQL fragments, string interpolation or partial matches.
_EQUAL = re.compile(
    r'(?:(?P<table>[A-Za-z_]\w*)\.)?(?P<column>[A-Za-z_]\w*)\s*=\s*'
    r"""(?:'(?P<quoted>[\w -]{1,40})'|"(?P<double>[\w -]{1,40})"|(?P<plain>[\w-]{1,40}))""")
_PAYMENT = {
    '已付款': ('paid', '已付款', '已支付'), '付款成功': ('paid', '已付款', '已支付'),
    '已支付': ('paid', '已付款', '已支付'), '支付成功': ('paid', '已付款', '已支付'),
    '待付款': ('pending', '待付款', '待支付'), '等待付款': ('pending', '待付款', '待支付'),
    '待支付': ('pending', '待付款', '待支付'), '未付款': ('unpaid', '未付款', '未支付'),
}
_REFUND_FLAGS = ('is_refunded', 'refunded', 'refund_flag')
_PAYMENT_COLUMNS = ('status', 'payment_status', 'pay_status')


def _one(values):
    if len(values) != 1:
        raise NeedsClarification(_HELP)
    return values[0]


def _known_value(tools, source, table, column, options):
    """Use one bounded, parameterized read. Multiple possible encodings are ambiguous."""
    name = quote_identifier(column)
    placeholders = ','.join('?' for _ in options)
    sql = (f'SELECT DISTINCT {name} COLLATE BINARY FROM {quote_identifier(table)} '
           f'WHERE {name} COLLATE BINARY IN ({placeholders}) LIMIT 2')
    try:
        with tools.connection(source, query=True, timeout_seconds=2) as db:
            values = [row[0] for row in db.execute(sql, options)]
    except sqlite3.Error as exc:
        raise NeedsClarification(_HELP) from exc
    return _one(values)


def _definition(text):
    text = unicodedata.normalize('NFKC', text).strip().removesuffix('。')
    text = re.sub(r'^(?:只统计|仅统计|只计算|仅计算|只包含|只包括|只算|统计|只看|仅限)\s*', '', text)
    if '=' not in text:
        text = re.sub(r'的?订单$', '', text)
    parts = re.split(r'\s*(?:并且|且|，|,|\s+AND\s+)\s*', text, flags=re.I)
    fields = []
    for part in parts:
        match = _EQUAL.fullmatch(part.strip())
        if match:
            table, column, quoted, double, plain = match.groups()
            value = quoted or double or plain
            if plain and plain.lower() in ('null', 'true', 'false'):
                raise NeedsClarification(_HELP)
            fields.append((table, (column.lower(),), value))
        elif part in _PAYMENT:
            fields.append(('orders', _PAYMENT_COLUMNS, _PAYMENT[part]))
        elif part in ('未退款', '没有退款', '未发生退款', '已退款'):
            fields.append(('orders', (*_REFUND_FLAGS, 'refund_status'), part == '已退款'))
        else:
            raise NeedsClarification(_HELP)
    if len(fields) > 6:
        raise NeedsClarification(_HELP)
    return fields


def _literal(value, declared):
    if isinstance(value, bool):
        raise NeedsClarification(_HELP)
    if re.search(r'CHAR|CLOB|TEXT', declared, re.I):
        return exp.Literal.string(str(value))
    if re.search(r'INT|REAL|NUMERIC|DECIMAL|FLOAT|DOUBLE|BOOL', declared, re.I):
        if re.fullmatch(r'0|[1-9]\d{0,14}', str(value)):
            return exp.Literal.number(str(value))
    raise NeedsClarification(_HELP)


@dataclass(frozen=True)
class FilterRule:
    table: str
    required: dict

    @classmethod
    def resolve(cls, entry, tools, source):
        fields = _definition(entry['value'])
        schema = tools.load_schema(source)
        candidates = []
        for table, info in schema.items():
            columns = {name.lower(): spec for name, spec in info['columns'].items()}
            if all((not target or table.lower() == target.lower()) and any(k in columns for k in keys)
                   for target, keys, _ in fields):
                candidates.append((table, columns))
        table, columns = _one(candidates)
        required = {}
        for _, keys, value in fields:
            key = _one([k for k in keys if k in columns])
            if key in required:
                raise NeedsClarification(_HELP)
            if isinstance(value, bool):
                if key == 'refund_status':
                    value = ('refunded', '已退款') if value else ('none', 'not_refunded', '未退款')
                else:
                    value = (int(value),)
            if isinstance(value, tuple):
                value = _known_value(tools, source, table, key, value)
            required[key] = _literal(value, columns[key]['type'])
        return cls(table, required)

    def apply(self, sql):
        """Return checked SQL and the names of any missing predicates added."""
        try:
            return self._apply(sql)
        except (SqlglotError, ValueError, TypeError, RecursionError) as exc:
            raise NeedsClarification(_UNSAFE) from exc

    def _apply(self, sql):
        statements = parse(sql, read='sqlite')
        if len(statements) != 1:
            raise NeedsClarification(_UNSAFE)
        tree = statements[0]
        if not isinstance(tree, exp.Select) or not tree.args.get('from_'):
            raise NeedsClarification(_UNSAFE)
        allowed = {'expressions', 'from_', 'where', 'group', 'order', 'limit', 'distinct'}
        table = tree.args['from_'].this
        if (any(value and key not in allowed for key, value in tree.args.items())
                or not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier)
                or table.name.lower() != self.table.lower() or table.db or table.catalog
                or len(list(tree.find_all(exp.Select))) != 1 or len(list(tree.find_all(exp.Table))) != 1
                or tree.find(exp.Window, exp.Filter, exp.Case, exp.Subquery, exp.Or, exp.Not)):
            raise NeedsClarification(_UNSAFE)
        for item in tree.expressions:
            projection = item.unalias()
            if isinstance(projection, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)):
                projection = projection.this
            if not isinstance(projection, (exp.Column, exp.Star)):
                raise NeedsClarification(_UNSAFE)
        seen = set()
        where = tree.args.get('where')
        if where:
            for test in _conjuncts(where.this):
                if not isinstance(test, exp.EQ):
                    raise NeedsClarification(_UNSAFE)
                column, value = _unwrap(test.left), _unwrap(test.right)
                if isinstance(column, exp.Literal):
                    column, value = value, column
                if (not isinstance(column, exp.Column) or not _column(column, column.name.lower(), table)
                        or not isinstance(value, exp.Literal)):
                    raise NeedsClarification(_UNSAFE)
                key = column.name.lower()
                if key in seen:
                    raise NeedsClarification(_UNSAFE)
                seen.add(key)
                if key in self.required and value != self.required[key]:
                    raise NeedsClarification(_CONFLICT)
        missing = [key for key in self.required if key not in seen]
        if not missing:
            return sql, []
        for key in missing:
            column = exp.column(key, table=table.alias_or_name, quoted=True)
            tree = tree.where(column.eq(self.required[key].copy()), copy=False)
        repaired = tree.sql(dialect='sqlite', comments=False)
        if parse(repaired, read='sqlite') != [tree]:
            raise NeedsClarification(_UNSAFE)
        return repaired, missing


class MemoryCheck:
    """One request, one owner and source. Never reuse a rule across requests."""

    def __init__(self, store, owner, source, entry, tools, emit, expected_sql=None):
        self.store, self.owner, self.source = store, owner, source
        self.ref = (entry['id'], entry['version'])
        self.rule = FilterRule.resolve(entry, tools, source)
        self.emit = emit
        self.expected_sql = expected_sql
        self.repaired = set()

    def ensure_current(self):
        entries = self.store.personal_memories(self.owner, self.source)
        if not any((e['id'], e['version']) == self.ref for e in entries):
            raise NeedsClarification(_STALE)

    def __call__(self, sql):
        self.ensure_current()
        checked, added = self.rule.apply(sql)
        # Check both the draft and the independent query-state reconstruction.
        # Neither may contradict the saved definition.
        if self.expected_sql:
            checked, inherited = self.rule.apply(self.expected_sql)
            added = sorted(set(added) | set(inherited))
        if added and self.rule.apply(checked)[1]:
            raise NeedsClarification(_UNSAFE)
        self.repaired.update(added)
        self.emit({'event': 'memory_filters_checked', 'added': added, 'model_call': False})
        return checked

    def report(self):
        return {'status': 'repaired' if self.repaired else 'matched',
                'added': sorted(self.repaired), 'checked': sorted(self.rule.required)}
