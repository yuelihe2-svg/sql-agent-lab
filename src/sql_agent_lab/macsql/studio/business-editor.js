/* A draft belongs to one open dialog and one data source. No writes until confirmation. */
(function (root) {
  'use strict';
  root.openBusinessEditor = async function (doc, source, request, locale, saved) {
    const t = (zh, en) => locale === 'en' ? en : zh;
    const path = '/api/sources/' + encodeURIComponent(source.id) + '/business';
    function el(tag, cls, text) {
      const node = doc.createElement(tag);
      if (cls) node.className = cls;
      if (text != null) node.textContent = text;
      return node;
    }
    function button(label, fn, cls = 'secondary') {
      const b = el('button', cls, label);
      b.type = 'button';
      b.onclick = fn;
      return b;
    }
    const dialog = el('dialog', 'business-editor');
    dialog.setAttribute('aria-label', t('业务指标', 'Business metrics'));
    const head = el('header'), main = el('div', 'be-main'), nav = el('nav'), footer = el('footer');
    let dirty = false, busy = false;
    function close() {
      if (!busy && (!dirty || root.confirm(t('放弃未保存的修改？', 'Discard unsaved changes?')))) dialog.close();
    }
    dialog.oncancel = e => { e.preventDefault(); close(); };
    dialog.onclose = () => dialog.remove();
    const heading = el('div');
    heading.append(el('h2', '', t('业务指标', 'Business metrics')), el('span', 'quiet', source.name));
    head.append(heading, button(t('关闭', 'Close'), close, 'text-action'));
    const status = el('div', 'be-status', t('正在分析表结构…', 'Inspecting schema…'));
    status.setAttribute('role', 'status');
    footer.append(status);
    dialog.append(head, nav, main, footer);
    doc.body.append(dialog);
    dialog.showModal();
    let info;
    try {
      info = await request(path);
      if (source.id !== info.datasource_id) throw Error(t('数据源已变化', 'Source changed'));
    } catch (error) { status.textContent = error.message; return; }
    if (!dialog.open) return;
    const config = info.config;
    const tables = config.tables, tableNames = Object.keys(tables);
    const metrics = Object.entries(config.metrics).map(([name, spec]) => ({name, spec}));
    const save = button(t('确认并保存', 'Confirm and save'), () => run('save'), 'be-primary');
    const previewButton = button(t('预览结果','Preview results'),() => run('preview'));
    footer.append(previewButton,save);
    const operations = {sum:t('求和','Sum'), avg:t('平均值','Average'), count:t('记录数','Count'),
      count_distinct:t('去重计数','Count distinct')};
    const kinds = {dimension:t('维度','Dimension'), measure:t('数值','Measure'),
      identifier:t('标识符','Identifier'), year:t('年份','Year'), date:t('日期','Date')};
    let tab = 0, selected = 0, table = tableNames[0], scope = {}, version = 0;
    const output = el('div', 'be-output');
    const note = info.revision[2] ? t('编辑已保存的配置', 'Editing saved settings') + ' · v' + info.revision[3]
      : t('推荐未生效，请核对单位和状态值。', 'Verify units and status codes before saving.');
    function invalidate(change = true) {
      dirty ||= change;
      version++;
      output.replaceChildren();
      status.textContent = note;
      status.classList.remove('be-error');
    }
    function error(message) {
      status.textContent = message;
      status.classList.add('be-error');
    }
    function field(title, control) {
      const label = el('label', 'be-field', title);
      control.setAttribute('aria-label', title);
      label.append(control);
      return label;
    }
    function input(title, value, update, hint = '', draft = true) {
      const node = el('input');
      node.value = value ?? '';
      node.placeholder = hint;
      node.autocomplete = 'off';
      node.oninput = () => { invalidate(draft); update(node.value); };
      return field(title, node);
    }
    function choice(title, options, value, update, draft = true) {
      const control = el('select');
      const pairs = Array.isArray(options) ? options.map(k => [k,k]) : Object.entries(options);
      if (!pairs.some(([k]) => k === (value || ''))) pairs.unshift([value || '', value ? value + ' ⚠' : '—']);
      for (const [key, label] of pairs) {
        const option = el('option', '', label || '—');
        option.value = key;
        control.append(option);
      }
      control.value = value || '';
      control.onchange = () => { invalidate(draft); update(control.value); render(); };
      return field(title, control);
    }
    function grid(...controls) {
      const wrap = el('div', 'be-grid');
      wrap.append(...controls);
      return wrap;
    }
    function columns(base, allowed) {
      return Object.keys(tables[base].fields).filter(k => allowed.includes(tables[base].fields[k].kind));
    }
    const linksTo = base => config.relations.filter(r => r.child === base).map(r => r.parent);
    const dims = spec => (spec.dimensions || []).map(d => d.split('.').pop());
    function constantFilters(spec, prefix = '') {
      const block = el('div', 'be-filters');
      const allowed = columns(spec.table, ['dimension','identifier']);
      const filters = spec.filters || {};
      for (const [key, value] of Object.entries(filters)) {
        const physical = tables[spec.table].fields[key]?.column;
        const numeric = info.types[spec.table]?.[physical] === 'integer';
        const row = grid(choice(prefix + t('筛选字段','Filter'), allowed.filter(k => k === key || !Object.hasOwn(filters,k)), key, k => {
          delete filters[key]; filters[k] = '';
        }), input(prefix + t('等于','Equals'), value, v => {
          filters[key] = numeric && /^-?\d+$/.test(v) && Number.isSafeInteger(Number(v)) ? Number(v) : v;
        }));
        const actions = el('div','be-actions');
        actions.append(button(t('移除条件','Remove filter'), () => { delete filters[key]; invalidate(); render(); }, 'text-action'));
        row.append(actions);
        block.append(row);
      }
      const unused = allowed.find(k => !Object.hasOwn(filters, k));
      const actions = block.lastChild?.lastChild || block;
      if (unused) actions.append(button('+ ' + (actions === block ? prefix + t('筛选条件','Filter') : t('条件','Filter')), () => {
        spec.filters = {...filters, [unused]: ''}; invalidate(); render();
      }, 'text-action'));
      return block;
    }
    function relationEditor() {
      main.append(el('p','quiet',t('仅列出数据库声明并能核对主键的关联。请勾选指标需要的关系。',
        'Choose verified foreign keys for the metrics.')));
      if (!info.links.length) main.append(el('p','', t('未找到可用外键。可按单表配置指标。','No eligible foreign keys. Use single-table metrics.')));
      for (const link of info.links) {
        const row = el('label','be-link'), check = el('input');
        check.type = 'checkbox';
        const pair = r => r.parent === link.parent && r.child === link.child;
        check.checked = config.relations.some(r => pair(r) && r.foreign_key === link.foreign_key);
        check.onchange = () => {
          config.relations = config.relations.filter(r => !pair(r));
          if (check.checked) config.relations.push(link);
          invalidate(); render();
        };
        const many = link.cardinality === 'one_to_many';
        row.append(check, el('code','',link.parent + '.' + tables[link.parent]?.key),
          el('b','',many ? t('一对多','1 to many') : t('一对一','1 to 1')),
          el('code','',link.child + '.' + link.foreign_key));
        main.append(row);
      }
    }
    function renameField(old, value) {
      const fields = tables[table].fields;
      if (!value || Object.hasOwn(fields, value)) {
        render(); error(t('字段名称不能为空或重复。','Use a unique field label.')); return;
      }
      tables[table].fields = Object.fromEntries(Object.entries(fields).map(([k,v]) => [k === old ? value : k,v]));
      for (const {spec} of metrics) {
        for (const item of [spec,spec.subtract]) {
          if (!item || item.table !== table) continue;
          if (item.field === old) item.field = value;
          if (item.year === old) item.year = value;
          if (item.filters) item.filters = Object.fromEntries(Object.entries(item.filters).map(([k,v]) => [k === old ? value : k,v]));
        }
        if (spec.dimensions) spec.dimensions = spec.dimensions.map(k =>
          k === table + '.' + old ? table + '.' + value : spec.table === table && k === old ? value : k);
      }
      scope = {}; render();
    }
    function fieldEditor() {
      if (!table) return;
      const spec = tables[table];
      main.append(grid(choice(t('数据表','Table'), tableNames, table, k => table = k, false),
        input(t('每行代表','Each row represents'),spec.label,v => spec.label = v)),
        el('p','quiet',t('主键','Primary key') + ' · ' + spec.key));
      for (const [name, f] of Object.entries(spec.fields)) {
        const label = input(t('业务含义','Label') + ' · ' + f.column, name, () => {});
        label.lastChild.onchange = e => renameField(name, e.target.value.trim());
        const row = grid(label, choice(t('用途','Role') + ' · ' + f.column, kinds, f.kind, k => {
          f.kind = k;
          if (k === 'measure') f.unit = ''; else delete f.unit;
        }));
        if (f.kind === 'measure') row.append(input(t('单位','Unit') + ' · ' + f.column, f.unit, v => f.unit = v));
        main.append(row);
      }
    }
    function metricEditor() {
      const rail = el('div','be-rail');
      metrics.forEach((m,i) => {
        const b = button(m.name, () => { selected = i; scope = {}; render(); }, 'be-pill');
        b.setAttribute('aria-pressed',String(selected === i)); rail.append(b);
      });
      if (tableNames.length) rail.append(button(t('+ 新指标','+ Metric'), () => {
        selected = metrics.length;
        metrics.push({name:t('新指标','Metric') + (selected+1),spec:{table:tableNames[0], aggregate:'count'}});
        scope = {}; invalidate(); render();
      },'text-action'));
      main.append(rail);
      if (!metrics.length) return;
      const item = metrics[selected], m = item.spec;
      const rule = el('p','be-rule');
      function describe(part) {
        const title = tables[part.table].label;
        const field = part.field && tables[part.table].fields[part.field];
        return [title, part.field, operations[part.aggregate || 'sum'], field?.unit ? '(' + field.unit + ')' : '']
          .filter(Boolean).join(' ');
      }
      rule.textContent = describe(m) + (m.subtract ? '  −  ' + describe(m.subtract) : '');
      main.append(rule);
      const nameField = input(t('指标名称','Metric'), item.name, v => {
        item.name = v.trim(); rail.children[selected].textContent = item.name;
      });
      main.append(grid(nameField, choice(t('数据表','Table'),tableNames,m.table,k => {
        item.spec = {table:k,aggregate:'count'}; scope = {};
      })));
      const values = columns(m.table, m.aggregate === 'count_distinct' ? ['dimension','identifier'] : ['measure']);
      const line = grid(choice(t('计算方式','Aggregate'), operations, m.aggregate, op => {
        m.aggregate = op;
        if (op !== 'sum') delete m.subtract;
        if (op === 'count') delete m.field;
        else m.field = columns(m.table,op === 'count_distinct' ? ['dimension','identifier'] : ['measure'])[0] || '';
      }));
      if (m.aggregate !== 'count') {
        const options = Object.fromEntries(values.map(k => {
          const f = tables[m.table].fields[k];
          return [k, [k,f.column,f.unit].filter(Boolean).join(' · ')];
        }));
        line.append(choice(t('计算字段','Measure'), options, m.field,k => m.field = k));
      }
      line.append(choice(t('时间依据','Time field'),['',...columns(m.table,['year','date'])],m.year,k => {
        if (k) m.year = k; else delete m.year; scope = {};
      }));
      main.append(line, constantFilters(m));
      const children = config.relations.filter(r => r.parent === m.table).map(r => r.child);
      if (m.aggregate === 'sum' && (children.length || m.subtract)) {
        const sub = m.subtract;
        const block = el('section','be-sub');
        const row = grid(choice(t('逐笔扣减','Subtract per record'),{'':t('不扣减','None'),
          ...Object.fromEntries(children.map(k=>[k,tables[k].label + ' · ' + k]))}, sub?.table, k => {
          if (k) m.subtract = {table:k,field:columns(k,['measure'])[0] || ''};
          else delete m.subtract;
        }));
        if (sub) row.append(choice(t('扣减字段','Deduction'),columns(sub.table,['measure']),sub.field,k => sub.field = k));
        block.append(row);
        if (sub) block.append(constantFilters(sub,t('扣减','Deduction ')));
        main.append(block);
      }
      const extra = el('details', 'be-extra');
      extra.append(el('summary','', t('筛选维度与别名','Dimensions and aliases') + ' · ' + dims(m).join('、')));
      const all = [m.table,...linksTo(m.table)].flatMap(k => columns(k,['dimension']).map(f => k === m.table ? f : k+'.'+f));
      for (const dim of new Set([...all,...(m.dimensions || [])])) {
        const label = el('label','be-check'), check = el('input');
        check.type = 'checkbox'; check.checked = (m.dimensions || []).includes(dim);
        check.onchange = () => {
          m.dimensions = check.checked ? [...(m.dimensions || []),dim] : m.dimensions.filter(k => k !== dim);
          scope = {}; invalidate(); render(); main.querySelector('.be-extra').open = true;
        };
        label.append(check,doc.createTextNode(dim)); extra.append(label);
      }
      extra.append(input(t('别名（用逗号分隔）','Aliases (comma separated)'),(m.aliases || []).join('，'),
        v => m.aliases = v.split(/[,，、]/).map(k=>k.trim()).filter(Boolean)));
      extra.append(button(t('移除此指标','Remove metric'), () => {
        metrics.splice(selected,1); selected = 0; scope = {}; invalidate(); render();
      },'text-action'));
      main.append(extra);
      const preview = el('section','be-preview');
      preview.append(el('h3','',t('试算','Preview')),el('p','quiet',t('以下条件仅用于试算，不会保存。','These filters apply only to this preview.')));
      const inputs = grid();
      if (m.year) inputs.append(input(t('年份','Year'),scope.year,v => scope.year = v,t('全部年份','All years'),false));
      for (const key of dims(m)) inputs.append(input(key,scope.filters?.[key], v => {
        scope.filters ||= {}; if (v) scope.filters[key] = v; else delete scope.filters[key];
      }, t('全部','All'),false));
      if (dims(m).length) inputs.append(choice(t('分组','Group by'),['',...dims(m)],scope.group,k => scope.group = k,false));
      if (!inputs.childElementCount) preview.querySelector('p').textContent = t('按上方口径试算全部记录。','Preview all matching records.');
      preview.append(inputs,output);
      main.append(preview);
    }
    function render() {
      invalidate(false);
      main.replaceChildren(); nav.replaceChildren();
      [t('指标口径','Metrics'),t('表与字段','Fields'),t('表关系','Relations')].forEach((name,i) => {
        const b = button(name, () => {tab=i; render(); main.scrollTop=0;}, 'be-tab');
        b.setAttribute('aria-pressed',String(tab === i)); nav.append(b);
      });
      save.disabled = !metrics.length;
      previewButton.hidden = tab !== 0 || !metrics.length;
      if (info.warnings.length) main.append(el('p','be-warning',info.warnings.join(' ')));
      [metricEditor,fieldEditor,relationEditor][tab]();
    }
    async function run(action) {
      if (busy) return;
      if (metrics.some(x => !x.name) || new Set(metrics.map(x => x.name)).size !== metrics.length)
        return error(t('指标名称不能为空或重复。','Use unique metric names.'));
      const saving = action === 'save';
      const stamp = version;
      status.textContent = saving ? t('正在保存…','Saving…') : t('正在试算…','Calculating…');
      output.replaceChildren();
      busy = true;
      save.disabled = true;
      previewButton.disabled = true;
      if (saving) main.inert = nav.inert = true;
      try {
        const response = await request(path, {action, revision: info.revision,
          config:{...config, metrics:Object.fromEntries(metrics.map(m=>[m.name,m.spec]))},
          ...(saving ? {} : {metric:metrics[selected].name,...scope})});
        if (version !== stamp || !dialog.open) return;
        if (response.datasource_id !== source.id) throw Error(t('数据源已变化','Source changed'));
        if (saving) {
          dialog.close(); saved(metrics.map(m=>m.name)); return;
        }
        const table = el('table');
        table.setAttribute('aria-label', t('试算结果','Preview'));
        for (const [i,row] of [response.columns, ...response.rows].entries()) {
          const tr = el('tr');
          for (const value of row) tr.append(el(i ? 'td' : 'th','',value === null ? 'NULL' : String(value)));
          table.append(tr);
        }
        const details = el('details');
        details.append(el('summary','',t('查看 SQL','View SQL')),el('pre','',response.sql));
        output.append(table,el('p','',response.basis),details);
        if (!response.rows.length) output.prepend(el('p','',t('没有匹配记录。','No matching rows.')));
        status.textContent = response.truncated ? t('仅显示部分结果。','Partial results.') : t('试算完成，尚未保存。','Preview only. Not saved.');
        output.scrollIntoView({block:'nearest'});
      } catch (ex) { if (stamp === version) error(ex.message); }
      finally { busy = false; main.inert = nav.inert = false; save.disabled = !metrics.length; previewButton.disabled = false; }
    }
    render();
  };
})(globalThis);
