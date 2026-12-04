function fmtKg(mg) {
  return `${(Number(mg || 0) / 1_000_000).toFixed(3)} kg`;
}

export function renderPoolMonitor(hostEl, poolsPayload) {
  const doc = globalThis.document;
  hostEl.replaceChildren();

  const wrap = doc.createElement('section');
  wrap.className = 'oasis-panel-section';

  const audit = poolsPayload?.audit;
  if (!audit) {
    const empty = doc.createElement('p');
    empty.className = 'oasis-muted';
    empty.textContent = 'Resource Pools awaiting catalog...';
    wrap.appendChild(empty);
    hostEl.appendChild(wrap);
    return;
  }

  const badge = doc.createElement('div');
  badge.className = audit.all_conserved ? 'oasis-pool-badge is-ok' : 'oasis-pool-badge is-err';
  badge.textContent = audit.all_conserved
    ? `Resource Pools: Δmass = ${audit.total_delta_mg} mg (CONSERVED)`
    : `Resource Pools VIOLATION: Δmass = ${audit.total_delta_mg} mg`;
  wrap.appendChild(badge);

  const table = doc.createElement('table');
  table.className = 'oasis-table';
  const thead = doc.createElement('thead');
  const hrow = doc.createElement('tr');
  for (const col of ['Element', 'Ambient', 'Build', 'Bound', 'Waste', 'Δ mg']) {
    const th = doc.createElement('th');
    th.textContent = col;
    hrow.appendChild(th);
  }
  thead.appendChild(hrow);
  table.appendChild(thead);

  const tbody = doc.createElement('tbody');
  for (const el of audit.elements || []) {
    const tr = doc.createElement('tr');
    const cells = [
      el.symbol,
      fmtKg(el.ambient_mg),
      fmtKg(el.build_mg),
      fmtKg(el.bound_mg),
      fmtKg(el.waste_mg),
      String(el.delta_mg),
    ];
    for (const val of cells) {
      const td = doc.createElement('td');
      td.textContent = val;
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  hostEl.appendChild(wrap);
}
