"""Check order-grain aggregates before execution, including role retries.

Only rebuild recognized SELECTs with a verified parent key and child links.
Keep parent filters in their own SELECT so the same memory and follow-up
checks apply before a one-row-per-order refund relation is attached.
"""
import re
import sqlite3

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from .answer_checks import NeedsClarification
from .initial_query_checks import _conjuncts, _unwrap
from .memory_checks import _known_value
from .query_state import resolve_filter_followup


_LINK = '无法核对订单主键和明细或退款的关联。请确认订单编号、外键及每行代表的记录。'
_SCOPE = '无法确认联表后的统计范围。请说明要统计哪些订单、按什么字段分组，以及是否需要筛选明细。'
_REFUND = '请确认退款口径。是按订单范围只扣成功退款，还是按退款发生时间统计？请注明退款状态和金额字段。'
_CATEGORY = '一笔订单可能跨多个分类。请明确按商品明细金额汇总，还是将整笔订单金额分摊到分类。'
_AMOUNT = '无法确认金额字段或单位。请明确订单金额和退款金额的字段及计量单位。'
_NOTES = {
    'gross': '按订单统计金额，每笔订单只计一次，不扣退款。',
    'count': '每笔订单只计一次。',
    'category_count': '每个分类内按订单编号去重，同一订单可出现在多个分类。',
    'category_lines': '按分类汇总商品明细金额，每条明细只计一次。',
    'net': '按订单汇总成功退款后扣减，无成功退款的订单保留原金额。',
    'refund': '按订单范围汇总成功退款，每笔退款只计一次。',
}
_SUCCESS = ('success', 'completed', 'succeeded', '成功', '退款成功', '已完成')
_CHILDREN = {'order_items', 'refunds'}
_ERRORS = (SqlglotError, ValueError, TypeError, RecursionError)


def _require(ok, prompt=_SCOPE):
    if not ok:
        raise NeedsClarification(prompt)


def _one(names, prompt):
    _require(len(names) == 1, prompt)
    return next(iter(names))


def _intent(text):
    if re.search(r'订单数|几笔订单|多少(?:笔|个)?订单', text):
        _require(not re.search(r'金额|销售额|退款|净额', text))
    if re.search(r'分类|品类', text):
        if re.search('明细金额|明细行金额', text) and not re.search('退款|分摊|订单数', text):
            return 'category_lines'
        if re.search(r'订单数|订单数量|几笔订单', text) and not re.search(r'金额|销售额|退款', text):
            return 'category_count'
        raise NeedsClarification(_CATEGORY)
    if re.search(r'净销售|净额|净收入|净实收|(?<!不)扣(?:除|掉)?(?:成功|已成功)?退款', text):
        return 'net'
    if re.search(r'订单数|几笔订单|多少(?:笔|个)?订单', text):
        return 'count'
    if re.search(r'销售额|销售总额|订单(?:的)?(?:总)?金额|订单总额|销售金额', text):
        return 'gross'
    if re.search(r'退款(?:总额|金额|总金额|额)|退了多少钱', text):
        return 'refund'
    raise NeedsClarification(_SCOPE)


def _valid_scope(text, metric):
    # Dropping a child relation is not equivalent to filtering by its existence.
    _require(not re.search(r'包含|含有|购买|买过|买了|至少|超过|大于|小于|有明细|无明细|仅有|未退款|'
                           r'有(?:过|发生过)?(?:成功的?)?退款|退款成功的订单|发生过退款|'
                           r'没有退款|退款时间|退款日期|退款发生|退款年份|退款月|部分退款|'
                           r'按(?:月|天|城市|地区|年|渠道)|分组|趋势|排名|平均|占比|比例|前\d+', text))
    if not metric.startswith('category_'):
        _require(not re.search(r'明细金额|指定商品|某个商品|含商品|有商品|指定品类|有订单明细', text))
    if metric in ('net', 'refund'):
        _require(bool(re.search(r'成功(?:的)?退款|退款成功|已完成(?:的)?退款', text))
                 and not re.search(r'待处理|失败|不扣|包括|所有退款|全部退款', text), _REFUND)
        _require('订单' in text or not re.search(r'\d{4}年', text), _REFUND)
    elif metric != 'category_count':
        _require('退款' not in text or '不扣退款' in text, _REFUND)


def _column(node, aliases, columns):
    _require(isinstance(node, exp.Column) and not node.db and not node.catalog)
    key = node.name.lower()
    if node.table:
        table = aliases.get(node.table.lower())
        _require(table and key in columns[table])
    else:
        table = _one([t for t in aliases.values() if key in columns[t]], _LINK)
    return table, key


def _simple_value(node, aliases, columns):
    _require(isinstance(node, exp.EQ))
    left, right = _unwrap(node.left), _unwrap(node.right)
    if isinstance(left, exp.Literal):
        left, right = right, left
    _require(isinstance(right, exp.Literal) and re.fullmatch(r'[\w -]{1,64}', right.this))
    return _column(left, aliases, columns), right


def _sum_arg(node):
    node = _unwrap(node)
    if isinstance(node, exp.Coalesce):
        _require(len(node.expressions) == 1 and node.expressions[0] == exp.Literal.number(0))
        return _sum_arg(node.this)
    _require(isinstance(node, exp.Sum), _AMOUNT)
    arg = _unwrap(node.this)
    if isinstance(arg, exp.Distinct):
        arg = _one(arg.expressions, _AMOUNT)
    if isinstance(arg, exp.Coalesce):
        _require(len(arg.expressions) == 1 and arg.expressions[0] == exp.Literal.number(0))
        arg = arg.this
    return arg


def _check_projection(node, metric, column, pk, amount, refund):
    if metric == 'category_lines':
        _require(column(_sum_arg(node)) == ('order_items', 'line_amount'), _CATEGORY)
        return
    if metric in ('count', 'category_count'):
        _require(isinstance(node, exp.Count))
        arg = node.this
        if isinstance(arg, exp.Distinct):
            arg = _one(arg.expressions, _SCOPE)
        _require(isinstance(arg, exp.Star) or column(arg) in (('orders', pk), ('order_items', 'order_id')))
        return
    node = _unwrap(node)
    if metric == 'net' and isinstance(node, exp.Sub):
        left, right = _sum_arg(node.left), _sum_arg(node.right)
    else:
        arg = _sum_arg(node)
        if metric == 'net' and isinstance(arg, exp.Sub):
            left, right = arg.left, arg.right
            if isinstance(right, exp.Coalesce):
                _require(len(right.expressions) == 1 and right.expressions[0] == exp.Literal.number(0))
                right = right.this
        else:
            expected = ('refunds', refund) if metric == 'refund' else ('orders', amount)
            _require(column(arg) == expected, _AMOUNT)
            return
    _require(column(left) == ('orders', amount) and column(right) == ('refunds', refund), _AMOUNT)


def aggregate_followup(text, previous, turns, lookup_city):
    """Reuse only a successful, scoped and untruncated order aggregate."""
    if not previous or not turns:
        return None
    metric = previous['metric']
    change = re.fullmatch(r'(?:那|再)?(?:扣除|扣掉|减去)成功退款(?:后)?呢?[？?。]*', text)
    if not change and not re.match(r'^(?:那.+呢|(?:年份|城市|状态)?(?:改为|改成|换成)|.+改为\d{4}年)', text):
        return None
    try:
        query = _one(parse(turns[0]['sql'], read='sqlite'), _SCOPE)
        _require(isinstance(query, exp.Select) and metric in _NOTES)
        scope = exp.select('*').from_('orders AS o')
        if query.args.get('where'):
            scope.set('where', query.args['where'].copy())
        sql = scope.sql(dialect='sqlite')
        if change:
            _require(metric == 'gross', _REFUND)
            return 'net', sql
        _, edited = resolve_filter_followup(text, [{**turns[0], 'sql': sql}], lookup_city=lookup_city)
        _require(edited, '请明确要更改的城市、年份或订单状态。')
        return metric, edited
    except _ERRORS as exc:
        raise NeedsClarification(_SCOPE) from exc


class OrderAggregates:
    def __init__(self, tools, source, question, memory=None):
        self.tools, self.source, self.question, self.memory = tools, source, question, memory
        self._approved = {}

    def report(self, sql):
        return self._approved.get(sql)

    def __call__(self, sql):
        if sql in self._approved:
            if self.memory:
                self.memory.ensure_current()
            return sql
        if re.search(r'\b(?:orders|order_items|refunds)\b', sql, re.I) and re.search(
                r'\b(?:sum|count|avg|total)\b', sql, re.I):
            try:
                statements = parse(sql, read='sqlite')
                tables = [table.name.lower() for tree in statements if tree for table in tree.find_all(exp.Table)]
                aggregates = [node for tree in statements if tree for node in tree.find_all(exp.AggFunc, exp.Anonymous)
                              if not isinstance(node, exp.Anonymous) or node.name.lower() == 'total']
                joined = 'orders' in tables and len(tables) > 1
                explicit = re.search(r'净销售|净额|净实收|净收入|成功的?退款|退款成功|不扣退款|分类|品类', self.question)
                distinct_sum = any(isinstance(node, exp.Sum) and isinstance(node.this, exp.Distinct)
                                   for node in aggregates)
                if aggregates and (joined or _CHILDREN.issubset(tables)
                                   or ('orders' in tables and distinct_sum)
                                   or (explicit and {'orders', *_CHILDREN}.intersection(tables))):
                    tree = _one(statements, _SCOPE)
                    metric = _intent(self.question)
                    _valid_scope(self.question, metric)
                    return self._build(tree, metric)
            except _ERRORS as exc:
                raise NeedsClarification(_SCOPE) from exc
        return self.memory(sql) if self.memory else sql

    def resume(self, metric, scope):
        try:
            return self._build(_one(parse(scope, read='sqlite'), _SCOPE), metric, resume=True)
        except _ERRORS as exc:
            raise NeedsClarification(_SCOPE) from exc

    def _build(self, tree, metric, *, resume=False):
        _require(isinstance(tree, exp.Select) and tree.args.get('from_'))
        _require(not any(value and key not in {'expressions', 'from_', 'joins', 'where', 'group', 'order'}
                         for key, value in tree.args.items()))
        _require(len(list(tree.find_all(exp.Select))) == 1 and not tree.find(exp.Or, exp.Not, exp.Window))
        joins = tree.args.get('joins') or []
        tables = [tree.args['from_'].this, *(j.this for j in joins)]
        _require(all(isinstance(t, exp.Table) and isinstance(t.this, exp.Identifier)
                     and not t.db and not t.catalog for t in tables), _LINK)
        aliases = {t.alias_or_name.lower(): t.name.lower() for t in tables}
        names = set(aliases.values())
        _require(len(names) == len(aliases) == len(tables) and 'orders' in names
                 and names <= {'orders', *_CHILDREN}, _LINK)
        schema = {k.lower(): v for k, v in self.tools.load_schema(self.source).items()}
        columns = {t: {k.lower(): v for k, v in data['columns'].items()} for t, data in schema.items()}
        required = set(names)
        if metric in ('net', 'refund'):
            required.add('refunds')
        if metric.startswith('category_'):
            required.add('order_items')
        _require(required <= columns.keys(), _LINK)
        pk = _one([k for k, spec in columns['orders'].items() if spec['pk']], _LINK)
        _require(pk in ('id', 'order_id'), _LINK)
        for child in required - {'orders'}:
            keys = [fk for fk in schema[child]['foreign_keys'] if fk['table'].lower() == 'orders']
            link = _one(keys, _LINK)
            _require(link['column'].lower() == 'order_id' and (link['target'] or pk).lower() == pk, _LINK)
            # A numeric child could otherwise coerce two distinct text keys
            # such as '1' and '01' to the same value during a join.
            if 'INT' not in columns['orders'][pk]['type'].upper():
                _require(all(re.search('TEXT|CHAR|CLOB', typ, re.I) for typ in (
                    columns['orders'][pk]['type'], columns[child]['order_id']['type'])), _LINK)

        def column(node):
            return _column(node, aliases, columns)

        def money(table, options):
            key = _one(options & columns[table].keys(), _AMOUNT)
            _require(re.search('INT|NUM|REAL|DEC|FLOAT|DOUBLE', columns[table][key]['type'], re.I), _AMOUNT)
            # SQLite allows NULL and non-numeric values even in numeric columns.
            # Refunds are checked separately, only for the selected success code.
            if table != 'refunds':
                try:
                    with self.tools.connection(self.source, query=True, timeout_seconds=2) as db:
                        invalid = db.execute(
                            f"SELECT 1 FROM {table} WHERE typeof({key}) NOT IN ('integer','real') LIMIT 1"
                        ).fetchone()
                except sqlite3.Error as exc:
                    raise NeedsClarification(_AMOUNT) from exc
                _require(not invalid, '存在空值或非数值金额，请确认如何处理这些记录。')
            return key

        amount = refund = code = None
        if metric in ('gross', 'net'):
            amount = money('orders', {'amount', 'total_amount', 'order_amount', 'amount_cents'})
        if metric in ('net', 'refund'):
            refund = money('refunds', {'amount', 'refund_amount', 'amount_cents'})
            _require(not amount or amount.endswith('_cents') == refund.endswith('_cents'), _AMOUNT)
            refund_key = _one([k for k, v in columns['refunds'].items() if v['pk']], _REFUND)
            _require(refund_key in ('id', 'refund_id') and 'status' in columns['refunds'], _REFUND)
            try:
                code = _known_value(self.tools, self.source, 'refunds', 'status', _SUCCESS)
                # A signed cash-flow ledger must not be subtracted as a positive refund.
                with self.tools.connection(self.source, query=True, timeout_seconds=2) as db:
                    invalid = db.execute(
                        f"SELECT 1 FROM refunds WHERE status=? AND (typeof({refund}) NOT IN "
                        f"('integer','real') OR {refund}<0) LIMIT 1", (code,)).fetchone()
            except (NeedsClarification, sqlite3.Error) as exc:
                raise NeedsClarification(_REFUND) from exc
            _require(not invalid, '发现负数、空值或非数值退款。请确认退款正负方向和空值处理方式。')

        parents, seen = {}, set()
        def predicate(test):
            (table, key), value = _simple_value(test, aliases, columns)
            _require((table, key) not in seen)
            seen.add((table, key))
            if table == 'refunds':
                _require(key == 'status' and code and value == exp.Literal.string(code), _REFUND)
            else:
                _require(table == 'orders' and key in ('city', 'year', 'status', 'payment_status',
                                                       'is_refunded', 'refund_status', 'refund_flag'))
                parents[key] = value

        for join in joins:
            _require(join.side in ('', 'LEFT') and join.kind in ('', 'INNER', 'OUTER')
                     and not join.method and join.args.get('on'), _LINK)
            linked = False
            for test in _conjuncts(join.args['on']):
                _require(isinstance(test, exp.EQ), _LINK)
                if isinstance(test.left, exp.Column) and isinstance(test.right, exp.Column):
                    pair = {column(test.left), column(test.right)}
                    child = join.this.name.lower()
                    if child == 'orders':
                        child = tables[0].name.lower()
                    _require(not linked and child in _CHILDREN and pair == {('orders', pk), (child, 'order_id')}, _LINK)
                    linked = True
                else:
                    _require(join.this.name.lower() == 'refunds' and
                             _simple_value(test, aliases, columns)[0] == ('refunds', 'status'), _LINK)
                    # A status test inside a discarded LEFT JOIN only restricts
                    # child matches. The same test in WHERE can exclude orders.
                    if code or join.side != 'LEFT':
                        predicate(test)
            _require(linked, _LINK)
        if tree.args.get('where'):
            for test in _conjuncts(tree.args['where'].this):
                predicate(test)
        if not resume:
            group = tree.args.get('group')
            if metric.startswith('category_'):
                _require(group and len(group.expressions) == 1 and len(tree.expressions) == 2
                         and column(group.expressions[0]) == ('order_items', 'category')
                         and column(tree.expressions[0].unalias()) == ('order_items', 'category'))
                if order := tree.args.get('order'):
                    _require(len(order.expressions) == 1 and not order.expressions[0].args.get('desc')
                             and column(order.expressions[0].this) == ('order_items', 'category'))
            else:
                _require(not group and not tree.args.get('order') and len(tree.expressions) == 1)
            _check_projection(tree.expressions[-1].unalias(), metric, column, pk, amount, refund)
            years = re.findall(r'([12]\d{3})年', self.question)
            if years:
                _require(len(years) == 1 and 'year' in columns['orders'])
                _require('year' not in parents or parents['year'].this == years[0])
                parents.setdefault('year', exp.Literal.number(years[0]))
            place = re.search(r'(?:\d{4}年|统计|计算|查看|查询)([\u4e00-\u9fff]{2,12}?)'
                              r'(?=全部订单|所有订单|已付款订单|已支付订单|有效订单|订单(?:的|销售|净销售|总金额|数))',
                              self.question)
            if place and place[1] not in ('所有', '全部', '已付款', '已支付', '有效'):
                city = place[1]
                _require('city' in columns['orders'])
                if 'city' not in parents:
                    values = self.tools.lookup_values(self.source, 'orders', 'city', city)
                    _require(city in values.get('values', ()))
                    parents['city'] = exp.Literal.string(city)
                _require(parents['city'].this == city)
            if 'city' in parents:
                _require(parents['city'].is_string and parents['city'].this in self.question)
            if not self.memory:
                _require(set(parents) <= {'year', 'city', 'status'})
                _require('year' not in parents or parents['year'].this in years)
                if 'status' in parents and not re.search('已付款|已支付', self.question):
                    _require(parents['status'].this in self.question)
            if re.search('已付款|已支付', self.question) and not self.memory:
                _require('status' in columns['orders'])
                try:
                    paid = _known_value(self.tools, self.source, 'orders', 'status', ('paid', '已付款', '已支付'))
                except NeedsClarification as exc:
                    raise NeedsClarification(_SCOPE) from exc
                _require('status' not in parents or parents['status'].this == paid)
                parents['status'] = exp.Literal.string(paid)

        scope = exp.select('*').from_('orders AS o')
        for key, value in parents.items():
            scope = scope.where(exp.column(key, table='o').eq(value.copy()))
        if self.memory:
            self.memory.ensure_current()
            _require(self.memory.rule.table.lower() == 'orders')
            scope = _one(parse(self.memory(scope.sql(dialect='sqlite')), read='sqlite'), _SCOPE)
        suffix = ' ' + scope.args['where'].sql(dialect='sqlite') if scope.args.get('where') else ''
        base = ' FROM orders AS o'
        if metric.startswith('category_'):
            _require('category' in columns['order_items'])
            if metric == 'category_lines':
                money('order_items', {'line_amount'})
                expression = 'SUM(i.line_amount) AS line_amount'
            else:
                expression = f'COUNT(DISTINCT o.{pk}) AS order_count'
            sql = (f'SELECT i.category, {expression}' + base
                   + f' JOIN order_items AS i ON i.order_id = o.{pk}' + suffix
                   + ' GROUP BY i.category ORDER BY i.category')
        else:
            if metric == 'gross':
                expression = f'SUM(o.{amount}) AS gross_amount'
            elif metric == 'count':
                expression = 'COUNT(*) AS order_count'
            else:
                literal = exp.Literal.string(code).sql(dialect='sqlite')
                # Group by the authoritative parent key. Different child spellings
                # (e.g. text '01' and '1') can both match one integer order.
                base += (f' LEFT JOIN (SELECT p.{pk} AS order_id, SUM(f.{refund}) AS refunded '
                         f'FROM refunds AS f JOIN orders AS p ON p.{pk} = f.order_id '
                         f'WHERE f.status = {literal} GROUP BY p.{pk}) AS r ON o.{pk} = r.order_id')
                expression = (f'SUM(o.{amount} - COALESCE(r.refunded, 0)) AS net_amount' if metric == 'net'
                              else 'SUM(COALESCE(r.refunded, 0)) AS refund_amount')
            sql = 'SELECT ' + expression + base + suffix
        unit = '金额单位为分。' if (amount or refund or '').endswith('_cents') else ''
        self._approved[sql] = {'metric': metric, 'basis': _NOTES[metric] + unit + suffix}
        return sql
