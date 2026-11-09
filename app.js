// Credit Cycle Monitor: renders credit_cycle_data.json (built by fetch_data.py).

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const PHASE_VARS = ['--early', '--mid', '--late', '--down'];
const phaseColor = (p) => css(PHASE_VARS[p]);
const $ = (id) => document.getElementById(id);
const fmt = (x, d = 2) => (x == null ? '—' : `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x).toFixed(d)}`);

function withAlpha(color, a) {
  // accepts #rrggbb
  const n = parseInt(color.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

async function main() {
  const data = await (await fetch('credit_cycle_data.json', { cache: 'no-cache' })).json();
  const tl = data.timeline;
  const last = tl[tl.length - 1];
  const phases = data.phases;

  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  Chart.defaults.color = css('--muted');
  Chart.defaults.borderColor = css('--line');

  renderHero(data, last, phases);
  renderClock(tl.slice(-12), phases);
  renderHistory(tl, phases);
  renderIndicators(data.indicators, phases);
  renderStats(data.phase_stats, phases);

  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => location.reload());
}

function renderHero(data, last, phases) {
  const p = phases[last.phase];
  $('hero-quarter').textContent = `${last.label}${data.latest_partial ? ' (quarter in progress)' : ''}`;
  $('hero-phase').textContent = p.name;
  $('hero-dot').style.background = phaseColor(last.phase);
  $('hero-desc').textContent = p.description;
  $('kpi-health').textContent = fmt(last.health);
  $('kpi-mom').textContent = fmt(last.momentum);
  $('kpi-n').textContent = last.indicators_used;
  const prev = data.timeline[data.timeline.length - 2];
  const since = (() => {
    let i = data.timeline.length - 1;
    while (i > 0 && data.timeline[i - 1].phase === last.phase) i--;
    return data.timeline[i].label;
  })();
  $('hero-note').textContent =
    `${p.name} since ${since}. Previous quarter (${prev.label}): ${phases[prev.phase].name}.` +
    (last.indicators_used < 6 ? ` Only ${last.indicators_used} of 6 inputs are published for ${last.label} so far; the rest are excluded, not carried forward.` : '');
  $('updated').textContent = `Data refreshed ${new Date(data.generated_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}`;
}

// ── Phase clock ───────────────────────────────────────────────────────────────
function renderClock(points, phases) {
  const lim = Math.max(1, ...points.flatMap((t) => [Math.abs(t.health), Math.abs(t.momentum) * 2.5])) * 1.15;
  const quadrants = {
    id: 'quadrants',
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea: a, scales: { x, y } } = chart;
      const cx = x.getPixelForValue(0);
      const cy = y.getPixelForValue(0);
      const q = [
        [a.left, a.top, cx, cy, 0, 'Early'], // health<0, mom>0
        [cx, a.top, a.right, cy, 1, 'Mid'],
        [cx, cy, a.right, a.bottom, 2, 'Late'],
        [a.left, cy, cx, a.bottom, 3, 'Downturn'],
      ];
      ctx.save();
      for (const [x0, y0, x1, y1, p, name] of q) {
        ctx.fillStyle = withAlpha(phaseColor(p), 0.08);
        ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
        ctx.fillStyle = phaseColor(p);
        ctx.font = '600 12px system-ui, sans-serif';
        ctx.textAlign = x0 < cx ? 'left' : 'right';
        ctx.textBaseline = y0 < cy ? 'top' : 'bottom';
        ctx.fillText(name, x0 < cx ? x0 + 8 : x1 - 8, y0 < cy ? y0 + 8 : y1 - 8);
      }
      ctx.restore();
    },
  };
  new Chart($('clock'), {
    type: 'scatter',
    data: {
      datasets: [{
        data: points.map((t) => ({ x: t.health, y: t.momentum, label: t.label })),
        showLine: true,
        borderColor: withAlpha(css('--fg').startsWith('#') ? css('--fg') : '#888888', 0.35),
        borderWidth: 1.5,
        pointRadius: points.map((_, i) => (i === points.length - 1 ? 7 : 3)),
        pointBackgroundColor: points.map((t) => phaseColor(t.phase)),
        pointBorderColor: points.map((t) => phaseColor(t.phase)),
      }],
    },
    options: {
      animation: false,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: (c) => `${c.raw.label}: health ${fmt(c.raw.x)}, momentum ${fmt(c.raw.y)}` } },
      },
      scales: {
        x: { min: -lim, max: lim, title: { display: true, text: 'Health →' }, grid: { color: (c) => (c.tick.value === 0 ? css('--muted') : 'transparent') }, ticks: { display: false } },
        y: { min: -lim / 2.5, max: lim / 2.5, title: { display: true, text: 'Momentum →' }, grid: { color: (c) => (c.tick.value === 0 ? css('--muted') : 'transparent') }, ticks: { display: false } },
      },
    },
    plugins: [quadrants],
  });
}

// ── History chart ─────────────────────────────────────────────────────────────
function renderHistory(tl, phases) {
  const bands = {
    id: 'bands',
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea: a, scales: { x } } = chart;
      const w = x.getPixelForValue(1) - x.getPixelForValue(0);
      ctx.save();
      ctx.fillStyle = css('--rec');
      for (let i = 0; i < tl.length; i++) {
        if (!(tl[i].recession > 0)) continue;
        let j = i;
        while (j + 1 < tl.length && tl[j + 1].recession > 0) j++;
        const x0 = Math.max(a.left, x.getPixelForValue(i) - w / 2);
        const x1 = Math.min(a.right, x.getPixelForValue(j) + w / 2);
        ctx.fillRect(x0, a.top, x1 - x0, a.bottom - a.top);
        i = j;
      }
      ctx.restore();
    },
  };

  const fg = css('--fg');
  const chart = new Chart($('history'), {
    type: 'line',
    data: {
      labels: tl.map((t) => t.label),
      datasets: [
        {
          label: 'Credit health',
          data: tl.map((t) => t.health),
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.25,
          yAxisID: 'y',
          segment: { borderColor: (c) => phaseColor(tl[c.p1DataIndex].phase ?? 1) },
          borderColor: fg,
        },
        {
          label: 'S&P 500',
          data: tl.map((t) => t.sp500),
          borderColor: css('--muted'),
          borderWidth: 1,
          borderDash: [4, 3],
          pointRadius: 0,
          yAxisID: 'sp',
          hidden: true,
        },
      ],
    },
    options: {
      animation: false,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            afterTitle: (items) => {
              const t = tl[items[0].dataIndex];
              return `${t.phase != null ? phases[t.phase].name : '—'}${t.recession > 0 ? ' · NBER recession' : ''}`;
            },
            label: (c) => (c.dataset.yAxisID === 'sp' ? `S&P 500: ${c.raw?.toLocaleString()}` : `Health: ${fmt(c.raw)}`),
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: false, callback: (v, i) => (tl[i].label.startsWith('Q1') && +tl[i].label.slice(3) % 5 === 0 ? tl[i].label.slice(3) : '') } },
        y: { title: { display: true, text: 'Health (z)' }, grid: { color: (c) => (c.tick.value === 0 ? css('--muted') : css('--line')) } },
        sp: { type: 'logarithmic', position: 'right', display: false, grid: { display: false }, ticks: { callback: (v) => ([100, 200, 500, 1000, 2000, 5000].includes(v) ? v : '') } },
      },
    },
    plugins: [bands],
  });

  $('sp-toggle').addEventListener('change', (e) => {
    chart.data.datasets[1].hidden = !e.target.checked;
    chart.options.scales.sp.display = e.target.checked;
    chart.update();
  });

  $('legend').innerHTML =
    phases.map((p, i) => `<span><i style="background:${phaseColor(i)}"></i>${p.name}</span>`).join('') +
    `<span><i style="background:${css('--rec')};border:1px solid ${css('--line')}"></i>NBER recession</span>`;
}

// ── Tables ────────────────────────────────────────────────────────────────────
function tag(p, phases) {
  return p == null ? '—' : `<span class="tag"><i style="background:${phaseColor(p)}"></i>${phases[p].name}</span>`;
}

function zbar(z) {
  if (z == null) return '—';
  const w = Math.min(Math.abs(z), 3) / 3 * 50;
  const left = z >= 0 ? 50 : 50 - w;
  const color = z >= 0 ? css('--mid') : css('--down');
  return `<span class="zbar"><b style="left:${left}%;width:${w}%;background:${color}"></b></span>${fmt(z)}`;
}

function renderIndicators(inds, phases) {
  $('ind-table').querySelector('tbody').innerHTML = inds
    .map((d) => {
      const unit = d.unit.startsWith('%') || d.unit === 'pp' ? (d.unit === '%' ? '%' : ` ${d.unit}`) : ` ${d.unit}`;
      const chgUnit = d.unit === '%' || d.unit === '% GDP' || d.unit === '% y/y' || d.unit === 'pp' ? ' pp' : '';
      return `<tr>
        <td>${d.name}<span class="sub">${d.description}</span></td>
        <td class="r">${d.value.toFixed(d.decimals)}${unit}<span class="sub">${d.data_quarter}${d.publication_lag_q ? ' · 1Q publication lag' : ''}</span></td>
        <td class="r">${d.change_1y == null ? '—' : fmt(d.change_1y, d.decimals) + chgUnit}</td>
        <td>${zbar(d.z)}${d.in_latest_composite ? '' : '<span class="sub">not yet in latest quarter</span>'}</td>
        <td>${tag(d.phase, phases)}</td>
      </tr>`;
    })
    .join('');
}

function renderStats(stats, phases) {
  const pct = (x, d = 0) => (x == null ? '—' : `${x.toFixed(d)}%`);
  $('stats-table').querySelector('tbody').innerHTML = stats
    .map((s) => `<tr>
      <td>${tag(s.phase, phases)}</td>
      <td class="r">${s.quarters} <span class="muted">(${pct(s.share)})</span></td>
      <td class="r">${pct(s.recession_within_4q_pct)}</td>
      <td class="r">${fmt(s.sp500_fwd_4q_median, 1)}%</td>
      <td class="r">${fmt(s.sp500_fwd_4q_mean, 1)}%</td>
      <td class="r">${pct(s.sp500_fwd_4q_hit)}</td>
    </tr>`)
    .join('');
}

main().catch((e) => {
  console.error(e);
  $('hero-quarter').textContent = 'Could not load credit_cycle_data.json';
});
