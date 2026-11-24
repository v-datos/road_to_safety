// Exercise the generated script with an SVG recording DOM.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

function element(tag) {
  return {
    tag, children: [], attrs: {}, events: {}, style: {},
    appendChild(child) { this.children.push(child); },
    set innerHTML(value) { this.markup = value; this.children = []; },
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(name, callback) { this.events[name] = callback; },
  };
}
const elements = new Map();
const document = {
  body: element('body'),
  querySelectorAll: () => [],
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element('div'));
    return elements.get(id);
  },
  createElement: element,
  createElementNS: (_, tag) => element(tag),
};
const context = vm.createContext({ document, window: { addEventListener() {} } });
const html = readFileSync(process.argv[2], 'utf8');
vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
const data = vm.runInContext('DATA', context);
const svg = id => document.getElementById(id).children[0].children;
const number = n => n.toLocaleString('en-US');

for (const measure of ['deaths', 'injuries']) {
  vm.runInContext(`currentCasMeasure = '${measure}'; renderCasualtiesDonut(); renderCasualtiesLine();`, context);
  const pooled = data.cas_pooled.filter(r => r.start_year === '2012' && r.end_year === '2021'
    && r.measure === measure && r.record_scenario === 'low');
  const total = pooled.reduce((sum, r) => sum + Number(r.count), 0);
  assert(total > 0);
  assert(svg('casualties-donut-chart').some(node => node.tag === 'text' && node.textContent === number(total)));
  const field = `${measure}_record_scenario_low`;
  const annual = data.cas_counts.filter(row => row.year === '1999');
  for (const [color, groups] of [
    ['#f59e0b', ['tractor_occupant']],
    ['#06b6d4', ['pedestrian', 'cyclist', 'motorcyclist']],
  ]) {
    const count = annual.filter(row => groups.includes(row.road_user_group))
      .reduce((sum, row) => sum + Number(row[field]), 0);
    const first = svg('casualties-line-chart').find(node => node.tag === 'circle' && node.attrs.fill === color);
    first.events.mouseenter({ clientX: 0, clientY: 0 });
    assert(document.body.children[0].markup.includes(`<strong>${number(count)}</strong>`));
  }
}

vm.runInContext('renderConditionsChart(); renderDecompositionChart(); renderVKTChart(); renderAgeChart();', context);
const bars = svg('conditions-chart').filter(node => node.tag === 'rect');
const expectedBars = data.cond_shares.filter(r => r.field === 'C_WTHR'
  && r.period === 'primary_2012_2021' && r.severity === 'all' && r.fatal_share_pct !== '').length;
assert.equal(bars.length, expectedBars);
assert(bars.every(node => Number.isFinite(node.attrs.width)));

const contributions = data.decomp_cats.filter(r => r.cohort === 'tractor');
assert(contributions.every(r => r.subset === 'observed'));
assert.equal(svg('decomp-chart').filter(node => node.tag === 'rect').length, contributions.length);

const rates = data.vkt_annual.filter(r => r.numerator_id === 'primary_observed_events')
  .sort((a, b) => Number(a.year) - Number(b.year));
const max = Math.max(...rates.map(r => Number(r.events_per_billion_modeled_vkt))) * 1.15;
const fatal = svg('vkt-chart').find(node => node.tag === 'path' && node.attrs.stroke === '#ef4444');
const plotted = [...fatal.attrs.d.matchAll(/[ML] \S+ (\S+)/g)].map(match => Number(match[1]));
assert.equal(plotted.length, rates.length);
rates.forEach((r, i) => assert(Math.abs(plotted[i] - (300 - 270 * r.fatal_events_per_billion_modeled_vkt / max)) < 1e-8));

const cohorts = data.age_cohorts.filter(r => r.period === '2012_2021' && r.adjusted_or_vs_0_to_2_years
  && r.adjusted_or_95_ci_low && r.adjusted_or_95_ci_high);
assert.equal(svg('age-chart').filter(node => node.tag === 'circle').length, cohorts.length);
