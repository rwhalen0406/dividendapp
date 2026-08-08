// Shared client-side helpers. Page-specific behavior lives in each template's
// {% block scripts %} for now; pull common bits in here as they emerge.

// Dependency-free inline-SVG line chart. No charting library is vendored (this app
// runs fully offline, no CDN dependency by design -- see docs/architecture-spec.md
// section 7), so this is a small hand-rolled renderer covering exactly what the app
// needs: a single-series line chart with gridlines, axis labels, and per-point
// tooltips (native <title>, no JS hover handling needed).
//
// container: a DOM element to render into (its contents are replaced).
// series: [{x: <label>, y: <number>}, ...] in display order.
// opts: { width, height, color, yFormat(v), title, yMin }
function renderLineChart(container, series, opts) {
  opts = Object.assign(
    { width: 600, height: 220, color: '#4f8cff', yFormat: (v) => v, title: '', yMin: 0 },
    opts || {}
  );
  container.innerHTML = '';

  if (!series || series.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.textContent = 'No data to chart yet.';
    container.appendChild(empty);
    return;
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${opts.width} ${opts.height}`);
  svg.setAttribute('width', '100%');
  svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  svg.classList.add('line-chart');

  const padding = { top: opts.title ? 28 : 12, right: 16, bottom: 28, left: 64 };
  const plotW = opts.width - padding.left - padding.right;
  const plotH = opts.height - padding.top - padding.bottom;

  const ys = series.map((p) => p.y);
  const yMinData = Math.min(opts.yMin, ...ys);
  const yMaxData = Math.max(opts.yMin, ...ys);
  const yMax = yMaxData + (yMaxData - yMinData) * 0.1 || 1;
  const yMin = yMinData;
  const yRange = yMax - yMin || 1;

  const xFor = (i) => padding.left + (series.length === 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);
  const yFor = (v) => padding.top + plotH - ((v - yMin) / yRange) * plotH;

  const steps = 4;
  for (let s = 0; s <= steps; s++) {
    const v = yMin + (yRange * s) / steps;
    const y = yFor(v);
    const line = document.createElementNS(SVG_NS, 'line');
    line.setAttribute('x1', padding.left);
    line.setAttribute('x2', opts.width - padding.right);
    line.setAttribute('y1', y);
    line.setAttribute('y2', y);
    line.setAttribute('class', 'chart-gridline');
    svg.appendChild(line);

    const label = document.createElementNS(SVG_NS, 'text');
    label.setAttribute('x', padding.left - 8);
    label.setAttribute('y', y + 4);
    label.setAttribute('text-anchor', 'end');
    label.setAttribute('class', 'chart-axis-label');
    label.textContent = opts.yFormat(v);
    svg.appendChild(label);
  }

  const xLabelEvery = Math.max(1, Math.ceil(series.length / 6));
  series.forEach((p, i) => {
    if (i % xLabelEvery !== 0 && i !== series.length - 1) return;
    const label = document.createElementNS(SVG_NS, 'text');
    label.setAttribute('x', xFor(i));
    label.setAttribute('y', opts.height - 8);
    label.setAttribute('text-anchor', 'middle');
    label.setAttribute('class', 'chart-axis-label');
    label.textContent = p.x;
    svg.appendChild(label);
  });

  const d = series.map((p, i) => `${i === 0 ? 'M' : 'L'} ${xFor(i).toFixed(1)} ${yFor(p.y).toFixed(1)}`).join(' ');
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', d);
  path.setAttribute('class', 'chart-line');
  path.setAttribute('stroke', opts.color);
  svg.appendChild(path);

  series.forEach((p, i) => {
    const circle = document.createElementNS(SVG_NS, 'circle');
    circle.setAttribute('cx', xFor(i));
    circle.setAttribute('cy', yFor(p.y));
    circle.setAttribute('r', 3);
    circle.setAttribute('fill', opts.color);
    const title = document.createElementNS(SVG_NS, 'title');
    title.textContent = `${p.x}: ${opts.yFormat(p.y)}`;
    circle.appendChild(title);
    svg.appendChild(circle);
  });

  if (opts.title) {
    const titleEl = document.createElementNS(SVG_NS, 'text');
    titleEl.setAttribute('x', padding.left);
    titleEl.setAttribute('y', 16);
    titleEl.setAttribute('class', 'chart-title');
    titleEl.textContent = opts.title;
    svg.appendChild(titleEl);
  }

  container.appendChild(svg);
}
