/* Tablo aktarimi ekrani */
'use strict';
const $ = (id) => document.getElementById(id);
const state = { conn: {}, view: 'source', items: [], targetItems: [], empty: {}, chosen: new Set(), live: {}, kinds: [], kind: 'table', job: null, loadNo: 0, targetNo: 0, log: [], lines: {} };
const LOADING = 'Yükleniyor…';
const since = {};                            // taraf -> yuklemenin basladigi an
const nf = new Intl.NumberFormat('tr-TR');

function node(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}
async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} :
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({ ok: false, error: 'Sunucu yanıtı okunamadı' }));
  if (!res.ok || data.ok === false) throw new Error(data.error || 'HTTP ' + res.status);
  return data;
}
function toast(msg, kind) {
  const t = node('div', 'toast ' + (kind || ''), msg);
  $('toasts').append(t);
  setTimeout(() => t.remove(), 7000);
}
function size(n) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (n >= 1024 && i < 4) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n) + ' ' + u[i];
}
const schemaOf = (role) => $(role).elements.schema.value;
const ready = () => state.conn.source && state.conn.target && schemaOf('source') && schemaOf('target');

/* ---- baglanti ---- */
function setButton(role, on) {
  const f = $(role), btn = f.querySelector('button');
  btn.textContent = on ? 'Bağlantıyı Kes' : 'Bağlan';
  btn.classList.toggle('danger', on);
  // Bagliyken alanlar kilitli: ekrandaki bilgi her zaman gercek baglantiyi gosterir.
  ['host', 'port', 'dbname', 'user', 'password'].forEach((k) => { f.elements[k].disabled = on; });
}
async function disconnect(role) {
  if (state.job) return toast('İşlem sürerken bağlantı kesilemez, önce durdurun', 'err');
  const btn = $(role).querySelector('button');
  btn.disabled = true;
  try {
    await api('/api/transfer/disconnect', { id: state.conn[role] });
    resetEnd(role, 'Bağlantı kesildi');
    load();
  } catch (e) { toast('Bağlantı kesilemedi: ' + e.message, 'err'); }
  btn.disabled = false;
}
function resetEnd(role, text, cls) {
  const f = $(role);
  delete state.conn[role];
  setButton(role, false);
  f.classList.remove('on', 'bad');
  if (cls) f.classList.add(cls);
  f.querySelector('.state').textContent = text;
  f.elements.schema.replaceChildren(new Option('Önce bağlanın', ''));
  f.elements.schema.disabled = true;
}
async function connect(role) {
  const f = $(role), btn = f.querySelector('button'), body = { role };
  ['host', 'port', 'dbname', 'user', 'password'].forEach((k) => { body[k] = f.elements[k].value; });
  resetEnd(role, 'Bağlanıyor…');
  btn.disabled = true;
  btn.classList.add('busy');
  btn.textContent = 'Bağlanıyor…';
  try {
    const d = await api('/api/transfer/connect', body);
    state.conn[role] = d.id;
    f.classList.add('on');
    setButton(role, true);
    f.querySelector('.state').textContent = 'Bağlı · PostgreSQL ' + d.version.split(' ')[0];
    const sel = f.elements.schema;
    sel.replaceChildren(new Option('Şema seçin', ''));
    d.schemas.forEach((s) => {
      const o = new Option(`${s.name} (${s.tables} tablo)${s.usable ? '' : ' · yetki yok'}`, s.name);
      o.disabled = !s.usable;
      sel.add(o);
    });
    sel.disabled = false;
  } catch (e) { resetEnd(role, e.message, 'bad'); }
  btn.classList.remove('busy');
  btn.disabled = false;
  load();
}

/* ---- liste ---- */
const listOf = () => (state.view === 'source' ? state.items : state.targetItems);

function show(view) {
  state.view = view;
  ['source', 'target'].forEach((r) => {
    const tab = $(r === 'source' ? 'tabSource' : 'tabTarget');
    tab.setAttribute('aria-selected', String(r === view));
    tab.tabIndex = r === view ? 0 : -1;
  });
  $('panel').setAttribute('aria-labelledby', view === 'source' ? 'tabSource' : 'tabTarget');
  document.querySelector('.objects').classList.toggle('target', view === 'target');
  render();
}

async function loadTarget() {
  const no = ++state.targetNo, schema = schemaOf('target');
  const done = (items, text) => {
    if (no !== state.targetNo) return;
    if (text === LOADING) since.target = Date.now();
    state.targetItems = items; state.empty.target = text; render();
  };
  if (!state.conn.target || !schema) return done([], 'Hedefe bağlanıp bir şema seçin.');
  done([], LOADING);
  try {
    const d = await api('/api/transfer/objects', { id: state.conn.target, schema, kind: state.kind });
    done(d.items, 'Hedef şemada bu türde nesne yok.');
  } catch (e) { done([], 'Liste alınamadı: ' + e.message); }
}
function load() { loadSource(); loadTarget(); }

async function loadSource() {
  const no = ++state.loadNo;
  state.items = []; state.chosen.clear(); state.live = {};
  const schema = schemaOf('source');
  if (!state.conn.source || !schema) return setEmpty('Kaynağa bağlanıp bir şema seçin.');
  since.source = Date.now();
  setEmpty(LOADING);
  try {
    const compare = ready();
    const d = compare
      ? await api('/api/transfer/compare', { source_id: state.conn.source, target_id: state.conn.target,
          source_schema: schema, target_schema: schemaOf('target'), kind: state.kind })
      : await api('/api/transfer/objects', { id: state.conn.source, schema, kind: state.kind });
    if (no !== state.loadNo) return;
    state.items = d.items;
    setEmpty('Bu şemada bu türde nesne yok.');
  } catch (e) {
    if (no === state.loadNo) setEmpty('Liste alınamadı: ' + e.message);
  }
}
const setEmpty = (text) => { state.empty.source = text; render(); };
const visible = () => {
  const q = $('search').value.trim().toLocaleLowerCase('tr');
  return listOf().filter((i) => i.name.toLocaleLowerCase('tr').includes(q));
};
const selectable = (i) => ['ready', 'create', 'merge', 'replace'].includes(i.status);
const isDef = () => state.kind === 'default';
const isTable = () => state.kind === 'table';
const isObj = () => !isDef() && !isTable();   // view, sequence, fonksiyon

function statusCell(i) {
  const td = node('td'), r = state.live[i.name];
  let cls = '', text;
  if (r) {
    if (r.state === 'done' && isDef()) { cls = 'ok'; text = r.added ? 'Default eklendi' : r.replaced ? 'Default değiştirildi' : 'Zaten aynı'; }
    else if (r.state === 'done' && isObj()) { cls = 'ok'; text = r.added ? 'Oluşturuldu' : r.replaced ? 'Last value ilerletildi' : 'Zaten var'; }
    else if (r.state === 'done') { cls = 'ok'; text = `${r.created ? 'Oluşturuldu' : 'Tamam'} · ${nf.format(r.inserted)} eklendi` + (r.skipped ? ` · ${nf.format(r.skipped)} zaten vardı` : ''); }
    else if (r.state === 'failed') { cls = 'err'; text = r.error; }
    else { cls = 'run'; text = 'Aktarılıyor' + (r.read ? ` · ${nf.format(r.read)} satır` : ''); }
  } else if (state.view === 'target') {
    if (!state.items.length) text = '–';
    else if (state.items.some((s) => s.name === i.name)) { cls = 'ok'; text = 'Kaynakta da var'; }
    else text = 'Yalnızca hedefte';
  } else if (isDef() && i.status) {
    [cls, text] = { ready: ['ok', 'Hedefte default yok · eklenecek'], replace: ['warn', 'Hedefte farklı · değiştirilecek'],
      same: ['', 'Zaten aynı'], blocked: ['err', i.reason] }[i.status];
  } else if (isObj() && i.status) {
    [cls, text] = { ready: ['ok', 'Hedefte yok · oluşturulacak'], replace: ['warn', 'Hedefte geride · ilerletilecek'],
      same: ['', state.kind === 'sequence' ? 'Hedef aynı veya ileride' : 'Hedefte zaten var'], blocked: ['err', i.reason] }[i.status];
  } else if (i.status === 'create') { cls = 'ok'; text = 'Hedefte yok · oluşturulup aktarılacak'; }
  else if (i.status === 'ready') { cls = 'ok'; text = 'Hazır · hedef boş'; }
  else if (i.status === 'merge') { cls = 'warn'; text = 'Hedef dolu · yalnızca eksikler eklenir'; }
  else if (i.status === 'blocked') { cls = 'err'; text = i.reason; }
  else text = 'Hedef şemayı seçin';
  const s = node('span', 'st ' + cls, text);
  if (!r) (i.notes || []).forEach((n) => s.append(node('small', '', n)));
  td.append(s);
  return td;
}
function tick() {
  const sec = Math.floor((Date.now() - since[state.view]) / 1000);
  $('loadTime').textContent = `${sec} sn geçti` + (sec >= 5 ? ' · tablo sayısı çoksa biraz sürebilir, çalışmaya devam ediyor' : '');
}
function render() {
  const loading = state.empty[state.view] === LOADING;
  $('loading').hidden = !loading;
  if (loading) {
    const kind = $('kind').selectedOptions[0];
    const text = `${state.view === 'source' ? 'Kaynak' : 'Hedef'} listesi yükleniyor: ${kind ? kind.text : ''}`;
    if ($('loadText').textContent !== text) $('loadText').textContent = text;
    tick();
  }
  const anyLoading = [state.empty.source, state.empty.target].includes(LOADING);
  $('refresh').disabled = anyLoading;
  $('refresh').classList.toggle('busy', anyLoading);
  $('refresh').textContent = anyLoading ? 'Yükleniyor' : 'Yenile';
  $('empty').textContent = state.empty[state.view] || '';
  [['tabSource', 'source', state.items], ['tabTarget', 'target', state.targetItems]].forEach(([id, role, items]) => {
    $(id).querySelector('span').textContent = schemaOf(role) ? `${schemaOf(role)} · ${state.empty[role] === LOADING ? '…' : items.length}` : '';
  });
  const def = isDef(), obj = isObj(), mine = state.view === 'source';
  const what = def ? 'default' : state.kind === 'sequence' ? 'last value' : 'durumu';
  $('h1').textContent = def ? 'Tablo.Kolon' : 'Ad';
  $('h2').textContent = def || obj ? `${mine ? 'Kaynak' : 'Hedef'} ${what}` : 'Satır (yaklaşık)';
  $('h3').textContent = def || obj ? `${mine ? 'Hedef' : 'Kaynak'} ${what}` : 'Boyut (yaklaşık)';
  ['h2', 'h3'].forEach((h) => { $(h).className = def || obj ? '' : 'r'; });
  $('par').classList.toggle('off', def || obj);
  $('seqBox').classList.toggle('off', !def);
  $('start').textContent = def ? 'Hedefe uygula' : obj ? 'Hedefte oluştur' : 'Transfer et';
  $('promise').textContent = def ? 'Yalnızca yeni eklenecek satırları etkiler, mevcut satırlar değişmez.' : state.kind === 'sequence' ? 'Hedefte geride olan sequence ilerletilir, hiçbiri geri alınmaz.' : obj ? 'Hedefte var olan nesnelerin üzerine yazılmaz.' : 'Hedefteki satırlar silinmez ve değiştirilmez.';
  $('search').placeholder = def ? 'Tablo veya kolon ara' : obj ? 'Ada göre ara' : 'Tablo ara';
  const list = visible();
  $('rows').replaceChildren(...list.map((i) => {
    const tr = node('tr', i.status === 'blocked' ? 'off' : '');
    tr.dataset.name = i.name;
    const c = node('td', 'c'), box = node('input');
    box.type = 'checkbox'; box.checked = state.chosen.has(i.name);
    box.disabled = !selectable(i) || !!state.job;
    box.setAttribute('aria-label', i.name + ' seç');
    box.onchange = () => { box.checked ? state.chosen.add(i.name) : state.chosen.delete(i.name); sync(); };
    c.append(box);
    if (!isTable()) {
      const shown = (v) => (v === undefined || v === null ? '–' : v);
      const other = state.view === 'source' ? i.target_value : (state.items.find((s) => s.name === i.name) || {}).value;
      tr.append(c, node('td', '', i.name), node('td', 'code', shown(i.value)), node('td', 'code', shown(other)), statusCell(i));
      return tr;
    }
    tr.append(c, node('td', '', i.name),
      node('td', 'r', i.rows === undefined || i.rows < 0 ? '–' : nf.format(i.rows)),
      node('td', 'r', i.bytes === undefined ? '–' : size(i.bytes)), statusCell(i));
    return tr;
  }));
  $('empty').hidden = loading || list.length > 0;
  if (!list.length && listOf().length) $('empty').textContent = 'Aramaya uyan kayıt yok.';
  sync();
}
function sync() {
  const list = state.view === 'source' ? visible().filter(selectable) : [];
  const on = list.filter((i) => state.chosen.has(i.name)).length;
  $('all').disabled = !list.length || !!state.job;
  $('all').checked = !!on && on === list.length;
  $('all').indeterminate = on > 0 && on < list.length;
  const blocked = state.items.filter((i) => i.status === 'blocked').length;
  $('count').textContent = isObj()
    ? `${state.chosen.size} nesne seçili` + (blocked ? ` · ${blocked} nesne aktarılamaz` : '')
    : isDef() ? `${state.chosen.size} kolon seçili` + (blocked ? ` · ${blocked} kolona uygulanamaz` : '')
    : `${state.chosen.size} tablo seçili` + (blocked ? ` · ${blocked} tablo aktarılamaz` : '');
  $('start').disabled = !state.chosen.size || !!state.job;
}

/* ---- log ---- */
function append(ev) {
  const box = $('console'), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  const time = new Date(ev.ts * 1000).toTimeString().slice(0, 8);
  const key = ev.level === 'progress' ? (ev.row ? ev.row.table : '*') : null;
  state.log.push(`[${time}] ${ev.level.toUpperCase()} ${ev.message}`);
  let line = key && state.lines[key];
  if (line) line.replaceChildren();          // ilerleme satiri yerinde guncellenir
  else { line = node('div', 'ev ev-' + ev.level); box.append(line); if (key) state.lines[key] = line; }
  line.append(node('span', 't', time), node('span', 'm', ev.message));
  if (ev.pct !== undefined || ev.level === 'result') $('bar').parentElement.classList.remove('wait');
  if (ev.pct !== undefined) $('bar').style.width = ev.pct + '%';
  if (ev.row) {
    state.live[ev.row.table] = ev.row;
    const tr = [...$('rows').children].find((r) => r.dataset.name === ev.row.table);
    const item = listOf().find((i) => i.name === ev.row.table);
    if (tr && item) tr.lastElementChild.replaceWith(statusCell(item));
    const all = Object.values(state.live), sum = (k) => all.reduce((a, r) => a + (r[k] || 0), 0);
    $('sDone').textContent = nf.format(all.filter((r) => r.state === 'done').length);
    $('sRows').textContent = nf.format(sum(state.jobKind === 'table' ? 'inserted' : 'added'));
    $('sSkip').textContent = nf.format(sum({ table: 'skipped', default: 'replaced', sequence: 'replaced' }[state.jobKind] || 'same'));
    $('sFail').textContent = nf.format(all.filter((r) => r.state === 'failed').length);
  }
  if (stick) box.scrollTop = box.scrollHeight;
}
function setStatus(cls, text) { $('dot').className = 'status-dot ' + cls; $('status').textContent = 'Canlı log · ' + text; }

function follow(id, kind) {
  const def = kind === 'default';
  state.jobKind = kind;
  // Sayfa yenilendiyse suren isin turune don.
  if (state.kind !== kind) { state.kind = kind; $('kind').value = kind; }
  const labels = !['table', 'default'].includes(kind)
    ? ['işlenen nesne', 'oluşturulan', kind === 'sequence' ? 'ilerletilen' : 'zaten vardı', 'hatalı nesne'] : def ? ['işlenen kolon', 'eklenen default', 'değiştirilen default', 'hatalı kolon']
    : ['tamamlanan tablo', 'eklenen satır', 'zaten vardı', 'hatalı tablo'];
  ['lDone', 'lRows', 'lSkip', 'lFail'].forEach((k, n) => { $(k).textContent = labels[n]; });
  state.job = id; state.live = {}; state.lines = {}; state.log = [];
  $('console').replaceChildren(); $('bar').style.width = '0';
  $('bar').parentElement.classList.add('wait');
  ['sDone', 'sRows', 'sSkip', 'sFail'].forEach((k) => { $(k).textContent = '0'; });
  $('cancel').disabled = false;
  setStatus('running', 'aktarım sürüyor');
  render();
  let seq = 0;
  const es = new EventSource(`/api/jobs/${id}/events`);
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.seq <= seq) return;               // yeniden baglaninca gecmis tekrar gelir
    seq = ev.seq;
    append(ev);
    if (ev.level !== 'result') return;
    es.close();
    state.job = null; $('cancel').disabled = true;
    const good = ev.status === 'tamam';
    if (good) $('bar').style.width = '100%';
    setStatus(good ? 'done' : 'fail', good ? 'tamamlandı' : ev.status === 'iptal' ? 'durduruldu' : 'hatalarla bitti');
    toast(ev.message, good ? 'ok' : 'err');
    state.chosen.clear();
    state.items.forEach((i) => {
      if ((state.live[i.name] || {}).state !== 'done') return;
      if (kind === 'table') { i.status = 'merge'; return; }
      Object.assign(i, { target_value: i.value, status: 'same', notes: [], create: [] });
    });
    render();
    loadTarget();                            // hedefin yeni satir sayilari ve boyutlari
  };
  es.onerror = () => { if (state.job) setStatus('fail', 'bağlantı koptu, yeniden deneniyor'); };
  es.onopen = () => { if (state.job) setStatus('running', 'aktarım sürüyor'); };
}

/* ---- baslatma ---- */
function ask() {
  const last = $('seqLast').value.trim();
  if (isDef() && last && !/^[1-9]\d*$/.test(last)) {
    $('seqLast').focus();
    return toast('Last value 1 veya daha büyük bir tam sayı olmalı', 'err');
  }
  const picked = state.items.filter((i) => state.chosen.has(i.name));
  $('cTitle').textContent = isDef() ? 'Default değerleri onayla' : isObj() ? 'Oluşturmayı onayla' : 'Aktarımı onayla';
  $('go').textContent = $('start').textContent;
  if (isDef()) {
    const swap = picked.filter((i) => i.status === 'replace').length;
    const lines = [`${picked.length} kolonun default değeri ${$('target').elements.dbname.value} / ${schemaOf('target')} hedefine uygulanacak.`,
      'Tablodaki mevcut satırlar değişmez; default yalnızca bundan sonra eklenen satırlarda geçerli olur.'];
    const seqs = new Set(picked.flatMap((i) => i.create.map((s) => s.name)));
    if (seqs.size) lines.push(`Hedefte olmayan ${seqs.size} sequence oluşturulacak: ${[...seqs].slice(0, 5).join(', ')}${seqs.size > 5 ? '…' : ''}. ` +
      (last ? `Last value ${last} olacak, sıradaki kayıt ${BigInt(last) + 1n} alacak. Bu değer tablodaki kayıtlarla karşılaştırılmaz.`
        : 'Last value tablodaki en büyük değerden alınacak.'));
    if (swap) lines.push(`${swap} kolonda hedefin şu anki default değeri kaynaktakiyle değiştirilecek. Eski değerler logda görünür.`);
    $('cBody').replaceChildren(...lines.map((t) => node('p', '', t)));
    $('confirm').classList.add('open');
    $('go').focus();
    return;
  }
  if (isObj()) {
    const ahead = picked.filter((i) => i.status === 'replace').length, warned = picked.filter((i) => i.notes.length).length;
    const lines = [];
    if (picked.length > ahead) lines.push(`${picked.length - ahead} nesne (${$('kind').selectedOptions[0].text}) ${$('target').elements.dbname.value} / ${schemaOf('target')} hedefinde oluşturulacak.`);
    if (ahead) lines.push(`${ahead} sequence hedefte geride; last value kaynaktaki değere ilerletilecek.`);
    lines.push('Var olan nesnelerin üzerine yazılmaz. Kullanıcı yetkileri (GRANT) taşınmaz.');
    if (warned) lines.push(`${warned} nesnede uyarı var, listede görebilirsiniz.`);
    $('cBody').replaceChildren(...lines.map((t) => node('p', '', t)));
    $('confirm').classList.add('open');
    $('go').focus();
    return;
  }
  const merge = picked.filter((i) => i.status === 'merge').length, noted = picked.filter((i) => i.notes.length).length;
  const db = (r) => `${$(r).elements.dbname.value} / ${schemaOf(r)}`;
  const text = [`${picked.length} tablonun verisi ${db('source')} kaynağından ${db('target')} hedefine yazılacak (yaklaşık ${size(picked.reduce((a, i) => a + i.bytes, 0))}).`,
    'Hedefteki satırlar silinmez ve değiştirilmez.'];
  const fresh = picked.filter((i) => i.status === 'create').length;
  if (fresh) text.push(`${fresh} tablo hedefte yok: kolonları, anahtarları, index ve default değerleriyle oluşturulacak. Kullanıcı yetkileri (GRANT) ve tetikleyiciler taşınmaz.`);
  if (merge) text.push(`${merge} tablo hedefte dolu: anahtarı hedefte bulunan satırlar atlanır, içerikleri farklı olsa bile güncellenmez.`);
  if (noted) text.push(`${noted} tabloda uyarı var, listede görebilirsiniz.`);
  $('cBody').replaceChildren(...text.map((t) => node('p', '', t)));
  $('confirm').classList.add('open');
  $('go').focus();
}
async function start() {
  $('confirm').classList.remove('open');
  $('start').disabled = true;
  const kind = state.kind;
  try {
    const d = await api('/api/transfer/run', { source_id: state.conn.source, target_id: state.conn.target,
      source_schema: schemaOf('source'), target_schema: schemaOf('target'),
      kind, sequence_last: $('seqLast').value.trim(), tables: [...state.chosen], workers: Number($('workers').value) });
    follow(d.job_id, kind);
  } catch (e) { toast(e.message, 'err'); sync(); }
}

async function init() {
  ['source', 'target'].forEach((role) => {
    const f = $(role);
    f.onsubmit = (e) => { e.preventDefault(); (state.conn[role] ? disconnect : connect)(role); };
    f.elements.schema.onchange = load;
  });
  const tabs = [$('tabSource'), $('tabTarget')];
  tabs.forEach((tab, n) => {
    tab.onclick = () => show(n ? 'target' : 'source');
    tab.onkeydown = (e) => { if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { tabs[1 - n].focus(); tabs[1 - n].click(); } };
  });
  $('kind').onchange = () => { if (state.job) { $('kind').value = state.kind; return toast('İşlem sürerken tür değiştirilemez'); } state.kind = $('kind').value; load(); };
  $('search').oninput = () => render();
  $('refresh').onclick = load;
  load();
  $('all').onchange = () => {
    visible().filter(selectable).forEach((i) => ($('all').checked ? state.chosen.add(i.name) : state.chosen.delete(i.name)));
    render();
  };
  $('start').onclick = ask;
  $('go').onclick = start;
  document.querySelectorAll('[data-close]').forEach((b) => { b.onclick = () => $('confirm').classList.remove('open'); });
  document.onkeydown = (e) => { if (e.key === 'Escape') $('confirm').classList.remove('open'); };
  $('cancel').onclick = async () => {
    $('cancel').disabled = true;
    try { await api(`/api/jobs/${state.job}/cancel`, {}); } catch (e) { toast(e.message, 'err'); }
  };
  $('filter').onchange = () => $('console').classList.toggle('bad', $('filter').value === 'bad');
  $('download').onclick = () => {
    const a = node('a');
    a.href = URL.createObjectURL(new Blob([state.log.join('\n')], { type: 'text/plain' }));
    a.download = 'dbferry-aktarim.log'; a.click(); URL.revokeObjectURL(a.href);
  };
  setInterval(() => { if (state.empty[state.view] === LOADING) tick(); }, 1000);
  try {
    const d = await api('/api/transfer/defaults');
    d.kinds.forEach((k) => $('kind').add(new Option(k.label, k.key)));
    ['source', 'target'].forEach((r) => Object.entries(d.last[r] || {}).forEach(([k, v]) => { $(r).elements[k].value = v; }));
    const jobs = (await api('/api/jobs')).jobs;
    const active = jobs.find((j) => ['table_transfer', 'apply_defaults', 'copy_objects'].includes(j.spec.type) && j.status === 'calisiyor');
    if (active) follow(active.id, active.spec.kind);
  } catch (e) { toast(e.message, 'err'); }
}
init();
