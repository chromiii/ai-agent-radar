let catalog;
let catalogLoad;
let catalogPage = 0;
let catalogFilters = {};
const pageSize = 15;

function databaseRows(sql, params = {}) {
  const [table] = catalog.exec(sql, params);
  return table ? table.values.map((values) => Object.fromEntries(
    table.columns.map((column, index) => [column, values[index]]),
  )) : [];
}

async function loadCatalog() {
  const library = new Promise((resolve, reject) => {
    if (typeof initSqlJs === 'function') {
      resolve();
      return;
    }
    const script = element('script');
    script.src = 'assets/sql-wasm-browser.js';
    script.onload = resolve;
    script.onerror = () => {
      script.remove();
      reject(new Error('SQLite loader unavailable'));
    };
    document.head.append(script);
  });
  const [response] = await Promise.all([fetch('radar.sqlite3', { cache: 'no-cache' }), library]);
  if (!response.ok) throw new Error(`Archive unavailable: ${response.status}`);
  const [SQL, bytes] = await Promise.all([
    initSqlJs({ locateFile: (file) => `assets/${file}` }), response.arrayBuffer(),
  ]);
  catalog = new SQL.Database(new Uint8Array(bytes));
  catalog.run('PRAGMA query_only = ON');

  for (const [id, sql] of [
    ['database-topic', 'SELECT DISTINCT topic AS value FROM event_topics ORDER BY topic COLLATE NOCASE'],
    ['database-source', 'SELECT DISTINCT domain AS value FROM sources ORDER BY domain COLLATE NOCASE'],
  ]) {
    for (const { value } of databaseRows(sql)) byId(id).append(new Option(value, value));
  }
}

function showDatabase() {
  if (catalog) {
    renderDatabase();
    return;
  }
  if (catalogLoad) return;
  const status = byId('database-status');
  status.textContent = '正在打开资料库…';
  catalogLoad = loadCatalog().then(() => {
    if (mode === 'database') renderDatabase();
  }).catch((error) => {
    console.error(error);
    catalog?.close();
    catalog = null;
    status.textContent = '暂时无法打开资料库。';
    const retry = buttonFor('重试', null, 'database-retry', showDatabase);
    status.append(' ', retry);
  }).finally(() => {
    catalogLoad = null;
  });
}

function renderDatabase() {
  const { query = '', topic = '', source = '', from = '', to = '' } = catalogFilters;
  const params = {};
  const clauses = [];
  const dateRange = [];
  for (const [index, token] of query.toLowerCase().split(/\s+/).filter(Boolean).entries()) {
    const key = `$word${index}`;
    params[key] = token;
    clauses.push(`(instr(lower(e.title || ' ' || e.summary), ${key}) > 0 OR EXISTS (
      SELECT 1 FROM event_topics t WHERE t.event_id = e.id AND instr(lower(t.topic || ' ' || t.subtopic), ${key}) > 0
    ))`);
  }
  if (topic) {
    params.$topic = topic;
    clauses.push('EXISTS (SELECT 1 FROM event_topics t WHERE t.event_id = e.id AND t.topic = $topic)');
  }
  if (source) {
    params.$source = source;
    clauses.push('EXISTS (SELECT 1 FROM sources s WHERE s.event_id = e.id AND s.domain = $source)');
  }
  if (from) {
    params.$from = from;
    dateRange.push('o.observed_on >= $from');
  }
  if (to) {
    params.$to = to;
    dateRange.push('o.observed_on <= $to');
  }
  if (dateRange.length) {
    clauses.push(`EXISTS (SELECT 1 FROM observations o WHERE o.event_id = e.id AND ${dateRange.join(' AND ')})`);
  }
  const where = clauses.length ? `WHERE ${clauses.join(' AND ')}` : '';
  const [{ total }] = databaseRows(`SELECT count(*) AS total FROM events e ${where}`, params);
  const records = databaseRows(`
    SELECT e.*, coalesce(e.published, e.first_seen) AS date,
      (SELECT json_group_array(url) FROM (SELECT url FROM sources WHERE event_id = e.id ORDER BY position)) AS urls,
      (SELECT json_group_array(topic || ' › ' || subtopic) FROM event_topics WHERE event_id = e.id) AS labels
    FROM events e ${where}
    ORDER BY e.last_seen DESC, date DESC, e.title COLLATE NOCASE, e.id
    LIMIT $limit OFFSET $offset`,
  { ...params, $limit: pageSize, $offset: catalogPage * pageSize });

  byId('database-results').replaceChildren(...records.map((row) => {
    const card = cardFor({ ...row, urls: JSON.parse(row.urls) }, 'database');
    const labels = JSON.parse(row.labels);
    if (labels.length) card.querySelector('h3').after(element('p', labels.join(' · '), 'meta'));
    return card;
  }));

  const pages = Math.ceil(total / pageSize);
  byId('database-status').textContent = total ? `${total} 条 · 第 ${catalogPage + 1} / ${pages} 页` : '没有符合条件的资料。';
  byId('database-pages').hidden = pages <= 1;
  byId('database-prev').disabled = catalogPage === 0;
  byId('database-next').disabled = catalogPage + 1 >= pages;
}

const catalogForm = byId('database-filters');
catalogForm.addEventListener('submit', (event) => {
  event.preventDefault();
  catalogFilters = Object.fromEntries(['query', 'topic', 'source', 'from', 'to'].map(
    (key) => [key, byId(`database-${key}`).value.trim()],
  ));
  catalogPage = 0;
  showDatabase();
});
catalogForm.addEventListener('reset', () => {
  catalogFilters = {};
  catalogPage = 0;
  showDatabase();
});
for (const [id, change] of [['database-prev', -1], ['database-next', 1]]) {
  byId(id).addEventListener('click', () => {
    catalogPage += change;
    renderDatabase();
  });
}
