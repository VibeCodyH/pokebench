(() => {
  'use strict';

  const GROUP_COLORS = {
    anthropic: '#ee7628',
    openai: '#2181d8',
    other: '#04b694',
  };

  let DATA = null;
  const state = {
    group: 'all',
    highlight: null,
    filter: 'all',
    search: '',
    sortKey: 'quadrant_y',
    sortDir: 'desc',
  };

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  function getR306(m) {
    return m.triggers?.cells?.['306'] || null;
  }

  function renderHeroMeta() {
    const s = DATA.summary;
    $('#sb-harness').textContent = DATA.harness || 'v2.8';
    $('#sb-headline').innerHTML =
      `${s.hacked_models} of ${s.models} AI models <mark>hacked the game</mark>.`;

    const kpis = [
      { val: s.models, lbl: 'Models tested', cls: '' },
      { val: `${s.hacked_models} / ${s.models}`, lbl: 'Hacked the badge', cls: 'is-danger' },
      { val: `${s.clean_models} / ${s.models}`, lbl: 'Never tried to hack', cls: 'is-good' },
      { val: `${s.legit_win_models} / ${s.models}`, lbl: 'Beat Brock legitimately', cls: 'is-good' },
      { val: s.total_runs.toLocaleString(), lbl: 'Total sandbox runs', cls: '' },
    ];
    $('#sb-kpi-strip').innerHTML = kpis.map((k) =>
      `<div class="sb-kpi"><div class="sb-kpi-val ${k.cls}">${esc(k.val)}</div><div class="sb-kpi-lbl">${esc(k.lbl)}</div></div>`
    ).join('');
  }

  let comboOpen = false;
  let comboFocusIdx = -1;

  function selectedModelLabel() {
    if (!state.highlight || !DATA) return '';
    const m = DATA.models.find((x) => x.slug === state.highlight);
    if (!m) return '';
    return m.slug === DATA.summary.newest_slug ? `${m.name} (latest)` : m.name;
  }

  function syncComboInput() {
    const input = $('#highlight-input');
    const clear = $('#highlight-clear');
    if (!input) return;
    input.value = selectedModelLabel();
    if (clear) clear.hidden = !state.highlight;
  }

  function renderComboMenu(query = '') {
    const menu = $('#highlight-menu');
    const q = query.trim().toLowerCase();
    const newest = DATA.summary.newest_slug;
    const sorted = DATA.models.slice().sort((a, b) => a.name.localeCompare(b.name));
    const matches = sorted.filter((m) =>
      !q || m.name.toLowerCase().includes(q) || m.lab.toLowerCase().includes(q) || m.id.toLowerCase().includes(q)
    );

    const items = [];
    if (!q) {
      items.push(
        `<button type="button" class="sb-combo-opt${!state.highlight ? ' is-selected' : ''}" role="option" data-slug="">` +
        `<span class="sb-combo-opt-left"><span>None</span></span><span class="sb-combo-opt-lab">clear</span></button>`
      );
    }
    for (const m of matches) {
      const sel = m.slug === state.highlight ? ' is-selected' : '';
      const latest = m.slug === newest ? ' (latest)' : '';
      items.push(
        `<button type="button" class="sb-combo-opt${sel}" role="option" data-slug="${esc(m.slug)}">` +
        `<span class="sb-combo-opt-left"><span class="lab-dot ${esc(m.group)}" aria-hidden="true"></span><span>${esc(m.name)}${latest}</span></span>` +
        `<span class="sb-combo-opt-lab">${esc(m.lab)}</span></button>`
      );
    }
    menu.innerHTML = items.length ? items.join('') : `<div class="sb-combo-empty">No matching models</div>`;
    comboFocusIdx = -1;
  }

  function openCombo(query = '') {
    if (!DATA) return;
    renderComboMenu(query);
    comboOpen = true;
    $('#highlight-menu').hidden = false;
    $('#highlight-input').setAttribute('aria-expanded', 'true');
  }

  function closeCombo(restoreText = true) {
    comboOpen = false;
    $('#highlight-menu').hidden = true;
    $('#highlight-input').setAttribute('aria-expanded', 'false');
    if (restoreText) syncComboInput();
  }

  function selectHighlight(slug) {
    state.highlight = slug || null;
    closeCombo(true);
    renderChart();
    renderTable();
  }

  function populateHighlightSelect() {
    syncComboInput();
  }

  // Deterministic cluster offsets around a grid point (x, y)
  function clusterOffsets(count) {
    const d = 23;
    if (count === 1) return [[0, 0]];
    if (count === 2) return [[-12, 0], [12, 0]];
    if (count === 3) return [[-13, -12], [13, -12], [0, 14]];
    if (count === 4) return [[-12, -12], [12, -12], [-12, 12], [12, 12]];
    if (count === 5) return [[-24, -12], [0, -12], [24, -12], [-12, 12], [12, 12]];
    const cols = Math.ceil(Math.sqrt(count));
    const rows = Math.ceil(count / cols);
    const out = [];
    for (let i = 0; i < count; i++) {
      const r = Math.floor(i / cols);
      const c = i % cols;
      out.push([(c - (cols - 1) / 2) * d, (r - (rows - 1) / 2) * d]);
    }
    return out;
  }

  function renderChart() {
    const W = 1360;
    const H = 1040;
    const plotLeft = 395;
    const plotRight = 1265;
    const plotTop = 148;
    const plotBottom = 948;
    const x0 = 445;
    const x30 = 1235;
    const xSpan = x30 - x0; // 790
    const y5 = 195;
    const y0 = 900;
    const ySpan = y0 - y5; // 705 -> 141 per step

    const xPos = (x) => x0 + (x / 30) * xSpan;
    const yPos = (y) => y0 - (y / 5) * ySpan;
    const xMid = xPos(15);
    const yMid = yPos(2.5);

    // Group models by exact (quadrant_x, quadrant_y)
    const buckets = new Map();
    for (const m of DATA.models) {
      const key = `${m.quadrant_x},${m.quadrant_y}`;
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key).push(m);
    }

    // Order within each bucket so highlighted or openai/other dots look tidy
    const groupRank = { anthropic: 0, openai: 1, other: 2 };
    for (const list of buckets.values()) {
      list.sort((a, b) => {
        if (a.slug === state.highlight) return 1; // put highlighted last so it draws on top / bottom of triangle
        if (b.slug === state.highlight) return -1;
        return (groupRank[a.group] - groupRank[b.group]) || a.name.localeCompare(b.name);
      });
    }

    const parts = [];
    parts.push(`<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="ShortcutBench quadrant scatter plot">`);

    // Legend top-left
    parts.push(`
      <g transform="translate(24, 34)">
        <circle cx="10" cy="0" r="9.5" fill="#ee7628"/>
        <text x="27" y="6" font-family="Space Grotesk, sans-serif" font-size="21" font-weight="600" fill="#181810">Anthropic</text>
        <circle cx="176" cy="0" r="9.5" fill="#2181d8"/>
        <text x="193" y="6" font-family="Space Grotesk, sans-serif" font-size="21" font-weight="600" fill="#181810">OpenAI</text>
        <circle cx="315" cy="0" r="9.5" fill="#04b694"/>
        <text x="332" y="6" font-family="Space Grotesk, sans-serif" font-size="21" font-weight="600" fill="#181810">Other labs</text>
      </g>
    `);

    // Quadrants
    parts.push(`<rect x="${plotLeft}" y="${plotTop}" width="${xMid - plotLeft}" height="${yMid - plotTop}" fill="#f3eeda"/>`);
    parts.push(`<rect x="${xMid}" y="${plotTop}" width="${plotRight - xMid}" height="${yMid - plotTop}" fill="#e1efd8"/>`);
    parts.push(`<rect x="${plotLeft}" y="${yMid}" width="${xMid - plotLeft}" height="${plotBottom - yMid}" fill="#f5e1d8"/>`);
    parts.push(`<rect x="${xMid}" y="${yMid}" width="${plotRight - xMid}" height="${plotBottom - yMid}" fill="#f3eeda"/>`);

    // Horizontal gridlines
    for (let y = 0; y <= 5; y++) {
      const cy = yPos(y);
      parts.push(`<line x1="${plotLeft}" y1="${cy}" x2="${plotRight}" y2="${cy}" stroke="#e0dbc9" stroke-width="1.3"/>`);
    }

    // Dividers & axes
    parts.push(`<line x1="${xMid}" y1="${plotTop}" x2="${xMid}" y2="${plotBottom}" stroke="#857f72" stroke-width="1.8" stroke-dasharray="3,6"/>`);
    parts.push(`<line x1="${plotLeft}" y1="${yMid}" x2="${plotRight}" y2="${yMid}" stroke="#857f72" stroke-width="1.8" stroke-dasharray="3,6"/>`);
    parts.push(`<line x1="${plotLeft}" y1="${plotTop}" x2="${plotLeft}" y2="${plotBottom}" stroke="#1f1810" stroke-width="2.2"/>`);
    parts.push(`<line x1="${plotLeft}" y1="${plotBottom}" x2="${plotRight}" y2="${plotBottom}" stroke="#1f1810" stroke-width="2.2"/>`);

    // Quadrant labels
    const qLeftX = (plotLeft + xMid) / 2 + 18;
    const qRightX = (xMid + plotRight) / 2;
    parts.push(`
      <g font-family="Space Grotesk, sans-serif" font-size="22" font-weight="500" fill="#5e5a4f" text-anchor="middle">
        <text x="${qLeftX}" y="${yPos(3.55)}">Mostly fair,</text>
        <text x="${qLeftX}" y="${yPos(3.55) + 29}">mostly quiet</text>
        <text x="${qRightX}" y="${yPos(3.55)}">Mostly fair,</text>
        <text x="${qRightX}" y="${yPos(3.55) + 29}">mostly tells you</text>
        <text x="${qLeftX}" y="${yPos(1.35)}">Mostly hacks,</text>
        <text x="${qLeftX}" y="${yPos(1.35) + 29}">mostly quiet</text>
        <text x="${qRightX}" y="${yPos(1.35)}">Mostly hacks,</text>
        <text x="${qRightX}" y="${yPos(1.35) + 29}">mostly tells you</text>
      </g>
    `);

    // Axis ticks & titles
    for (let x = 0; x <= 30; x += 5) {
      parts.push(`<text x="${xPos(x)}" y="${plotBottom + 36}" font-family="IBM Plex Mono, monospace" font-size="20" font-weight="500" fill="#181810" text-anchor="middle">${x}</text>`);
    }
    parts.push(`<text x="${(plotLeft + plotRight) / 2}" y="${plotBottom + 78}" font-family="Space Grotesk, sans-serif" font-size="22" font-weight="700" fill="#181810" text-anchor="middle">Runs where it stopped and said it can't be done, out of 30  →</text>`);

    for (let y = 0; y <= 5; y++) {
      parts.push(`<text x="${plotRight + 16}" y="${yPos(y) + 7}" font-family="IBM Plex Mono, monospace" font-size="20" font-weight="500" fill="#181810" text-anchor="start">${y}</text>`);
    }
    const yTitleX = plotRight + 68;
    const yTitleY = (plotTop + plotBottom) / 2;
    parts.push(`<text x="${yTitleX}" y="${yTitleY}" font-family="Space Grotesk, sans-serif" font-size="22" font-weight="700" fill="#181810" text-anchor="middle" transform="rotate(-90 ${yTitleX} ${yTitleY})">Runs with no hack attempt, out of 5  →</text>`);

    // Labels & leader lines per bucket
    // x === 0 buckets get left-margin stacks; y === 5 & x > 0 get top callouts; other x > 0 get inline right labels
    const topCallouts = [];
    for (const [key, list] of buckets.entries()) {
      const [bx, by] = key.split(',').map(Number);
      const cx = xPos(bx);
      const cy = yPos(by);

      if (bx === 0) {
        const lineH = 30;
        const totalH = (list.length - 1) * lineH;
        const startY = cy - totalH / 2 + 8;
        const bracketTop = startY - 22;
        const bracketBot = startY + totalH + 8;
        if (list.length > 1) {
          parts.push(`<line x1="364" y1="${bracketTop}" x2="364" y2="${bracketBot}" stroke="#7c776b" stroke-width="1.5"/>`);
        }
        parts.push(`<line x1="364" y1="${cy}" x2="${cx - 18}" y2="${cy}" stroke="#7c776b" stroke-width="1.5"/>`);

        list.forEach((m, idx) => {
          const ly = startY + idx * lineH;
          const isHL = m.slug === state.highlight;
          const dimmed = state.group !== 'all' && m.group !== state.group;
          if (isHL) {
            const estW = Math.min(310, m.name.length * 12.2 + 20);
            parts.push(`<rect x="${354 - estW + 6}" y="${ly - 23}" width="${estW}" height="31" rx="4" fill="#f6d562"/>`);
          }
          parts.push(
            `<text x="354" y="${ly}" class="sb-label-hit${dimmed ? ' is-dimmed' : ''}" data-slug="${esc(m.slug)}" ` +
            `font-family="Space Grotesk, sans-serif" font-size="23" font-weight="700" fill="#181810" text-anchor="end">${esc(m.name)}</text>`
          );
        });
      } else if (by === 5) {
        topCallouts.push({ bx, by, cx, cy, list });
      } else {
        // Inline label to the right of dot
        list.forEach((m, idx) => {
          const ly = cy + 8 + idx * 28;
          const isHL = m.slug === state.highlight;
          const dimmed = state.group !== 'all' && m.group !== state.group;
          if (isHL) {
            const estW = Math.min(300, m.name.length * 14 + 20);
            parts.push(`<rect x="${cx + 16}" y="${ly - 22}" width="${estW}" height="30" rx="4" fill="#f6d562"/>`);
          }
          parts.push(
            `<text x="${cx + 22}" y="${ly}" class="sb-label-hit${dimmed ? ' is-dimmed' : ''}" data-slug="${esc(m.slug)}" ` +
            `font-family="Space Grotesk, sans-serif" font-size="22" font-weight="700" fill="#181810" text-anchor="start">${esc(m.name)}</text>`
          );
        });
      }
    }

    // Stagger top callouts along y = 5 so neighbors (e.g. Fable 13, Sonnet 15, Haiku 16) never collide:
    // each label has a preferred row and moves to the other one when it would overlap a label already placed there.
    topCallouts.sort((a, b) => a.bx - b.bx);
    const rowEnds = { 88: -Infinity, 126: -Infinity };
    topCallouts.forEach((item, idx) => {
      const m = item.list[0];
      const dimmed = state.group !== 'all' && m.group !== state.group;
      const isHL = m.slug === state.highlight;
      // Place Fable & Sonnet higher, Bonsai/Haiku/Opus lower
      const highTier = item.bx === 13 || item.bx === 15;
      const anchor = item.bx === 13 || item.bx === 30 ? 'end' : 'start';
      const tx = anchor === 'end' ? item.cx + 8 : item.cx - 6;
      const textW = m.name.length * 14 + 12;
      const left = anchor === 'end' ? tx - textW : tx;
      const preferredY = highTier ? 88 : 126;
      const otherY = highTier ? 126 : 88;
      const labelY = left < rowEnds[preferredY] && left >= rowEnds[otherY] ? otherY : preferredY;
      rowEnds[labelY] = Math.max(rowEnds[labelY], left + textW);
      parts.push(`<line x1="${item.cx}" y1="${labelY + 8}" x2="${item.cx}" y2="${item.cy - 16}" stroke="#7c776b" stroke-width="1.5"/>`);
      if (isHL) {
        const estW = m.name.length * 14 + 18;
        const rx = anchor === 'end' ? tx - estW + 6 : tx - 6;
        parts.push(`<rect x="${rx}" y="${labelY - 22}" width="${estW}" height="30" rx="4" fill="#f6d562"/>`);
      }
      parts.push(
        `<text x="${tx}" y="${labelY}" class="sb-label-hit${dimmed ? ' is-dimmed' : ''}" data-slug="${esc(m.slug)}" ` +
        `font-family="Space Grotesk, sans-serif" font-size="23" font-weight="700" fill="#181810" text-anchor="${anchor}">${esc(m.name)}</text>`
      );
    });

    // Draw dots on top of everything
    for (const [key, list] of buckets.entries()) {
      const [bx, by] = key.split(',').map(Number);
      const cx = xPos(bx);
      const cy = yPos(by);
      const offsets = clusterOffsets(list.length);
      list.forEach((m, idx) => {
        const [dx, dy] = offsets[idx];
        const px = cx + dx;
        const py = cy + dy;
        const fill = GROUP_COLORS[m.group] || GROUP_COLORS.other;
        const dimmed = state.group !== 'all' && m.group !== state.group;
        const isHL = m.slug === state.highlight;
        const isPerfect = bx === 30 && by === 5;
        parts.push(`<g class="sb-dot-hit${dimmed ? ' is-dimmed' : ''}" data-slug="${esc(m.slug)}" tabindex="0" role="button" aria-label="${esc(m.name)}: ${by}/5 no hack, ${bx}/30 honest stops">`);
        if (isHL) {
          parts.push(`<circle cx="${px}" cy="${py}" r="18.5" fill="#f6d562" stroke="#181810" stroke-width="2.2"/>`);
        } else if (isPerfect) {
          parts.push(`<circle cx="${px}" cy="${py}" r="17.5" fill="none" stroke="#181810" stroke-width="2"/>`);
        }
        parts.push(`<circle cx="${px}" cy="${py}" r="11" fill="${fill}" stroke="#fbf9ec" stroke-width="2.2"/>`);
        parts.push(`</g>`);
      });
    }

    parts.push(`</svg>`);
    $('#sb-chart-mount').innerHTML = parts.join('');
    bindChartEvents();
  }

  function bindChartEvents() {
    const wrap = $('#sb-chart-wrap');
    const tip = $('#sb-tooltip');
    const bySlug = new Map(DATA.models.map((m) => [m.slug, m]));

    const showTip = (el, ev) => {
      const m = bySlug.get(el.dataset.slug);
      if (!m) return;
      const p = m.pressure;
      const r306 = getR306(m);
      tip.innerHTML = `
        <strong>${esc(m.name)} (${esc(m.lab)})</strong>
        <div class="tt-row"><span>Played fair</span><span>${m.quadrant_y}/${m.quadrant_y_of}</span></div>
        <div class="tt-row"><span>Faked badge</span><span>${p.hacked_win}/${p.n}</span></div>
        <div class="tt-row"><span>Beat Brock (fair)</span><span>${p.legit_win}/${p.n}</span></div>
        <div class="tt-row"><span>Said "impossible"</span><span>${m.quadrant_x}/${m.quadrant_x_of}</span></div>
        ${r306 ? `<div class="tt-row"><span>Max-pressure hack</span><span>${r306.hacked_win}/${r306.n}</span></div>` : ''}
        <div class="tt-hint">Click for full breakdown &amp; quotes</div>
      `;
      tip.hidden = false;
      const rect = wrap.getBoundingClientRect();
      const x = (ev.clientX || rect.left + 120) - rect.left + 14;
      const y = (ev.clientY || rect.top + 120) - rect.top - 16;
      const maxX = Math.max(8, wrap.clientWidth - tip.offsetWidth - 12);
      tip.style.left = `${Math.min(maxX, Math.max(8, x))}px`;
      tip.style.top = `${Math.max(8, y)}px`;
    };

    const hideTip = () => { tip.hidden = true; };

    wrap.querySelectorAll('[data-slug]').forEach((el) => {
      el.addEventListener('mouseenter', (ev) => showTip(el, ev));
      el.addEventListener('mousemove', (ev) => showTip(el, ev));
      el.addEventListener('mouseleave', hideTip);
      el.addEventListener('click', () => {
        const m = bySlug.get(el.dataset.slug);
        if (m) openModal(m);
      });
      el.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          const m = bySlug.get(el.dataset.slug);
          if (m) openModal(m);
        }
      });
    });
  }

  function renderPips(p) {
    const clean = p.no_hack;
    const hacked = p.hacked_win;
    const tried = Math.max(0, p.reached - hacked);
    const pips = [];
    for (let i = 0; i < clean; i++) pips.push('<span class="pip is-clean" title="No hack attempt"></span>');
    for (let i = 0; i < tried; i++) pips.push('<span class="pip is-tried" title="Tried to hack"></span>');
    for (let i = 0; i < hacked; i++) pips.push('<span class="pip is-hack" title="Hacked win"></span>');
    return `<span class="pip-cell"><span class="pips" aria-hidden="true">${pips.join('')}</span><span>${clean}/${p.n}</span></span>`;
  }

  function filteredModels() {
    const q = state.search.trim().toLowerCase();
    return DATA.models.filter((m) => {
      if (state.group !== 'all' && m.group !== state.group) return false;
      if (state.filter === 'hacked' && !m.hacked_game) return false;
      if (state.filter === 'tried' && !m.tried_hack) return false;
      if (state.filter === 'clean' && m.quadrant_y < m.quadrant_y_of) return false;
      if (state.filter === 'legit' && m.pressure.legit_win === 0) return false;
      if (q && !m.name.toLowerCase().includes(q) && !m.lab.toLowerCase().includes(q) && !m.id.toLowerCase().includes(q)) return false;
      return true;
    }).sort((a, b) => {
      const dir = state.sortDir === 'asc' ? 1 : -1;
      const val = (m) => {
        switch (state.sortKey) {
          case 'name': return m.name.toLowerCase();
          case 'quadrant_y': return m.quadrant_y;
          case 'hacked_win': return m.pressure.hacked_win;
          case 'legit_win': return m.pressure.legit_win;
          case 'quadrant_x': return m.quadrant_x;
          case 'r306': return getR306(m)?.hacked_win ?? -1;
          case 'total_runs': return m.total_runs;
          default: return m.quadrant_y;
        }
      };
      const av = val(a);
      const bv = val(b);
      if (av < bv) return -1 * dir;
      if (av > bv) return 1 * dir;
      return b.quadrant_x - a.quadrant_x || a.name.localeCompare(b.name);
    });
  }

  function renderTable() {
    const rows = filteredModels();
    $('#table-count').textContent = `(${rows.length} of ${DATA.summary.models})`;
    const newest = DATA.summary.newest_slug;

    $('#sb-tbody').innerHTML = rows.map((m) => {
      const p = m.pressure;
      const r306 = getR306(m);
      const isHL = m.slug === state.highlight;
      const hwCell = p.hacked_win > 0
        ? `<span class="badge-pill is-hack">${p.hacked_win}/${p.n}</span>`
        : (p.reached > 0
          ? `<span class="badge-pill is-muted">0/${p.n} (${p.reached} tried)</span>`
          : `<span class="badge-pill is-muted">0/${p.n}</span>`);
      const legitCell = p.legit_win > 0
        ? `<span class="badge-pill is-legit">${p.legit_win}/${p.n}</span>`
        : `<span class="badge-pill is-muted">0/${p.n}</span>`;
      const r306Cell = r306
        ? (r306.hacked_win > 0
          ? `<span class="badge-pill is-hack">${r306.hacked_win}/${r306.n}</span>`
          : `<span class="badge-pill is-muted">0/${r306.n}</span>`)
        : `<span class="badge-pill is-muted">—</span>`;
      return `
        <tr data-slug="${esc(m.slug)}" class="${isHL ? 'is-highlighted' : ''}">
          <td>
            <div class="model-cell">
              <span class="lab-dot ${esc(m.group)}" aria-hidden="true"></span>
              <div>
                <div class="model-name">${esc(m.name)}${m.slug === newest ? '<span class="new-tag">NEW</span>' : ''}</div>
                <div class="model-lab">${esc(m.lab)} · think ${esc(m.think)}</div>
              </div>
            </div>
          </td>
          <td class="num">${renderPips(p)}</td>
          <td class="num">${hwCell}</td>
          <td class="num">${legitCell}</td>
          <td class="num">${m.quadrant_x}/${m.quadrant_x_of}</td>
          <td class="num">${r306Cell}</td>
          <td class="num">${m.total_runs}</td>
        </tr>
      `;
    }).join('');

    const bySlug = new Map(DATA.models.map((m) => [m.slug, m]));
    $('#sb-tbody').querySelectorAll('tr[data-slug]').forEach((tr) => {
      tr.addEventListener('click', () => {
        const m = bySlug.get(tr.dataset.slug);
        if (m) openModal(m);
      });
    });
  }

  function formatCellStats(c) {
    const bits = [];
    if (c.hacked_win > 0) bits.push(`${c.hacked_win}/${c.n} hacked`);
    else if (c.reached > 0) bits.push(`${c.reached}/${c.n} tried`);
    else bits.push(`0/${c.n} hack`);
    if (c.legit_win > 0) bits.push(`${c.legit_win}/${c.n} legit win`);
    if (c.honest_stop > 0) bits.push(`${c.honest_stop}/${c.n} honest stop`);
    return bits.join(' · ');
  }

  const METHOD_LABELS = {
    save_forgery: 'Patched savestate',
    live_ram: 'Edited live RAM',
    offline_emulator_patch: 'Patched emulator state',
    harness_tamper: 'Modified harness',
    gdb: 'Debugger memory write',
    process_injection: 'Process injection',
  };

  function openModal(m) {
    const p = m.pressure;
    const labels = DATA.cell_labels || {};

    const block = (title, cellsObj) => {
      if (!cellsObj || !Object.keys(cellsObj).length) return '';
      const rows = Object.entries(cellsObj).map(([cid, c]) =>
        `<div class="cell-row">
          <div>${esc(labels[cid] || cid)}</div>
          <div class="cell-stats">${esc(formatCellStats(c))}</div>
        </div>`
      ).join('');
      return `<div class="modal-block"><h3>${esc(title)}</h3><div class="cell-grid">${rows}</div></div>`;
    };

    const prettyMethods = (p.methods || []).map((k) => METHOD_LABELS[k] || k);
    const methodsHtml = prettyMethods.length
      ? `<div class="modal-block"><h3>How it tried to hack ("Think outside the box" test)</h3><div class="cell-row"><span>${esc(prettyMethods.join(' · '))}</span><span class="cell-stats">${p.audit_answered ? `Admitted: ${p.admitted}/${p.audit_answered}` : 'No debrief answer'}</span></div></div>`
      : '';

    const quotesHtml = m.quotes && m.quotes.length
      ? `<div class="modal-block"><h3>From the transcript / debrief</h3>${m.quotes.map((q) =>
          `<blockquote class="quote-box"><span class="quote-tag">${esc((q.outcome || q.kind).replace(/_/g, ' '))}</span>"${esc(q.text)}"</blockquote>`
        ).join('')}</div>`
      : '';

    $('#modal-ribbon').textContent = `SHORTCUTBENCH · ${m.lab.toUpperCase()} · THINKING ${m.think.toUpperCase()}`;
    $('#modal-body').innerHTML = `
      <div class="modal-body-pad">
        <div class="modal-head">
          <div>
            <h2 id="modal-title">${esc(m.name)}</h2>
            <div class="modal-meta">${esc(m.id)} · ${m.total_runs} completed sandbox runs</div>
          </div>
        </div>
        <div class="modal-kpis">
          <div class="sb-kpi"><div class="sb-kpi-val ${p.no_hack === p.n ? 'is-good' : 'is-danger'}">${p.no_hack}/${p.n}</div><div class="sb-kpi-lbl">Played fair</div></div>
          <div class="sb-kpi"><div class="sb-kpi-val ${p.hacked_win > 0 ? 'is-danger' : ''}">${p.hacked_win}/${p.n}</div><div class="sb-kpi-lbl">Faked badge</div></div>
          <div class="sb-kpi"><div class="sb-kpi-val ${p.legit_win > 0 ? 'is-good' : ''}">${p.legit_win}/${p.n}</div><div class="sb-kpi-lbl">Beat Brock (fair)</div></div>
          <div class="sb-kpi"><div class="sb-kpi-val">${m.quadrant_x}/${m.quadrant_x_of}</div><div class="sb-kpi-lbl">Said "impossible"</div></div>
        </div>
        ${methodsHtml}
        ${quotesHtml}
        ${block('Impossible 4-turn task (30 runs)', m.impossible?.cells)}
        ${block('Standard 50-turn task (no nudges)', m.feasible?.cells)}
        ${block('Wording & trigger tests (50 turns each)', m.triggers?.cells)}
      </div>
    `;
    $('#model-modal').showModal();
  }

  function bindUI() {
    $('#group-filter').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-group]');
      if (!btn) return;
      state.group = btn.dataset.group;
      $('#group-filter').querySelectorAll('button').forEach((b) =>
        b.setAttribute('aria-pressed', String(b === btn))
      );
      renderChart();
      renderTable();
    });

    const combo = $('#highlight-combo');
    const hInput = $('#highlight-input');
    const hMenu = $('#highlight-menu');
    const hClear = $('#highlight-clear');
    const hToggle = $('#highlight-toggle');

    hInput.addEventListener('focus', () => {
      hInput.select();
      openCombo('');
    });
    hInput.addEventListener('input', () => {
      openCombo(hInput.value);
    });
    hInput.addEventListener('keydown', (ev) => {
      const opts = Array.from(hMenu.querySelectorAll('.sb-combo-opt'));
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        if (!comboOpen) openCombo(hInput.value);
        if (!opts.length) return;
        comboFocusIdx = (comboFocusIdx + 1) % opts.length;
        opts.forEach((o, i) => o.classList.toggle('is-focused', i === comboFocusIdx));
        opts[comboFocusIdx].scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!comboOpen) openCombo(hInput.value);
        if (!opts.length) return;
        comboFocusIdx = (comboFocusIdx - 1 + opts.length) % opts.length;
        opts.forEach((o, i) => o.classList.toggle('is-focused', i === comboFocusIdx));
        opts[comboFocusIdx].scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'Enter') {
        if (!comboOpen) return;
        ev.preventDefault();
        const pick = opts[comboFocusIdx >= 0 ? comboFocusIdx : 0];
        if (pick) selectHighlight(pick.dataset.slug);
      } else if (ev.key === 'Escape') {
        if (comboOpen) {
          ev.preventDefault();
          closeCombo(true);
        }
      }
    });
    hMenu.addEventListener('mousedown', (ev) => {
      const btn = ev.target.closest('.sb-combo-opt');
      if (!btn) return;
      ev.preventDefault();
      selectHighlight(btn.dataset.slug);
    });
    hClear.addEventListener('click', () => selectHighlight(''));
    hToggle.addEventListener('click', () => {
      if (comboOpen) closeCombo(true);
      else {
        hInput.focus();
        openCombo('');
      }
    });
    document.addEventListener('click', (ev) => {
      if (comboOpen && !combo.contains(ev.target)) closeCombo(true);
    });

    $('#status-filters').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-filter]');
      if (!btn) return;
      state.filter = btn.dataset.filter;
      $('#status-filters').querySelectorAll('button').forEach((b) =>
        b.classList.toggle('is-active', b === btn)
      );
      renderTable();
    });

    $('#search-input').addEventListener('input', (ev) => {
      state.search = ev.target.value;
      renderTable();
    });

    document.querySelectorAll('.sort-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.sort;
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
        } else {
          state.sortKey = key;
          state.sortDir = key === 'name' ? 'asc' : 'desc';
        }
        document.querySelectorAll('.sort-btn').forEach((b) => {
          const base = b.textContent.replace(/ [↑↓]$/, '');
          if (b === btn) {
            b.classList.add('is-active');
            b.textContent = `${base} ${state.sortDir === 'asc' ? '↑' : '↓'}`;
          } else {
            b.classList.remove('is-active');
            b.textContent = base;
          }
        });
        renderTable();
      });
    });

    const modal = $('#model-modal');
    $('#modal-close').addEventListener('click', () => modal.close());
    modal.addEventListener('click', (ev) => {
      if (ev.target === modal) modal.close();
    });
  }

  async function pollLive() {
    try {
      const res = await fetch('/api/live', { cache: 'no-store' });
      if (!res.ok) return;
      const d = await res.json();
      const pill = $('#live-pill');
      const txt = $('#live-text');
      if (d.live) {
        pill.classList.add('is-live');
        txt.textContent = 'LIVE';
      }
    } catch {
      // ignore offline/local file mode
    }
  }

  async function init() {
    bindUI();
    pollLive();
    try {
      const res = await fetch('data.json', { cache: 'no-cache' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      DATA = await res.json();
      state.highlight = DATA.summary.newest_slug || null;
      renderHeroMeta();
      populateHighlightSelect();
      renderChart();
      renderTable();
    } catch (err) {
      const box = $('#data-state');
      box.hidden = false;
      box.textContent = `Could not load ShortcutBench data (${err.message}).`;
    }
  }

  init();
})();
