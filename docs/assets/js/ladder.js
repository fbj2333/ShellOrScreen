import {h, svg} from './dom.js';
import {get, set} from './state.js';
import {pct, linear, label, chartTable, tableSwitch} from './scale.js';

export default function ladder({ablation, models}) {
  const conditions = ablation.conditions;
  const channels = conditions.filter(c => c.kind === 'channel_rule');
  const progression = conditions.filter(c => c.kind !== 'channel_rule');
  const stages = [...channels, ...progression];
  const series = models.filter(m => m.in_ablation).map(model => ({
    ...model, values: stages.map(c => ablation.by_model[model.id][c.id].pct)
  }));
  const average = {name: 'Average', values: stages.map(c => ablation.average[c.id])};
  const compact = matchMedia('(max-width: 800px)');
  let mode = get('ladder') === 'models' ? 'models' : 'avg';
  const picker = h('select', {}, h('option', {value: ''}, 'All models'),
    series.map(m => h('option', {value: m.id}, m.name)));
  picker.value = series.find(m => m.id === get('model'))?.id ?? '';
  picker.onchange = () => { set({model: picker.value}); draw(); };
  const highlight = h('label', {class: 'highlight'}, 'Highlight model: ', picker);
  const graphic = h('div', {class: 'guidance-graphic'});
  const note = h('p', {class: 'caption'});
  const plot = h('div', {}, highlight, graphic, note);
  const table = chartTable('Prompt guidance success rates (%)', ['Model', ...conditions.map(c => c.label)],
    [...series, average].map(m => [m.name, ...conditions.map(c => pct(m.values[stages.indexOf(c)]))]));
  const view = tableSwitch(plot, table, get('ladderView') === 'table', on => set({ladderView: on ? 'table' : 'chart'}));
  const modes = h('div', {class: 'chart-modes', role: 'group', 'aria-label': 'Chart series'});
  for (const [id, name] of [['avg', 'Average'], ['models', 'Per model']]) {
    const button = h('button', {'data-mode': id}, name);
    button.onclick = () => {
      mode = id;
      set({ladder: mode});
      if (plot.hidden) view.click();
      draw();
    };
    modes.append(button);
  }
  document.querySelector('#guidance').append(h('figure', {},
    h('figcaption', {}, h('h2', {}, 'What changes when assistants are told more?'),
      h('p', {}, 'Seven models ran one task from each of the 61 templates. The two channel rules, ' +
      'Prefer shell (Claude Code) and Act on screen (MyPCBench), were tested separately against the unguided baseline. ' +
      'The three situational additions were tested cumulatively.')),
    h('div', {class: 'chart-controls'}, modes, view), plot, table));

  function chart(modelsToPlot, mini = false) {
    const narrow = compact.matches;
    const width = narrow ? 360 : 880;
    const bottom = mini ? 116 : narrow ? 190 : 254;
    const position = linear(0, stages.length - 1 + 0.45, narrow ? 44 : 54, width - (narrow ? 34 : 80));
    const x = i => position(i < channels.length ? i : i + 0.45);
    const y = linear(0, 100, bottom, 18);
    const node = svg('svg', {viewBox: '0 0 ' + width + ' ' + (bottom + 55), tabindex: 0, role: 'group',
      'aria-label': (mini ? modelsToPlot[0].name : 'Prompt guidance') + ' success rates (%). Use arrow keys to inspect conditions.'});
    for (const tick of mini ? [0, 50, 100] : [0, 25, 50, 75, 100]) {
      node.append(svg('line', {x1: x(0), x2: x(stages.length - 1), y1: y(tick), y2: y(tick), class: 'grid-rule'}),
        label(x(0) - (narrow ? 12 : 8), y(tick) + 4, tick, {'text-anchor': 'end'}));
    }
    stages.forEach((stage, i) => {
      const text = narrow ? stage.label.replace('Reminder + ', '+ ') : stage.label;
      const parts = text.split(' + ');
      const lines = narrow && parts[0].includes(' ') ? parts[0].split(/ (?=[^ ]+$)/) : [parts[0]];
      lines.push(...parts.slice(1).map(part => '+ ' + part));
      lines.forEach((line, j) => node.append(label(x(i), bottom + 18 + 13 * j, line, {'text-anchor': 'middle'})));
      if (mode === 'avg') {
        const scores = series.map(m => m.values[i]);
        node.append(svg('line', {class: 'score-range', x1: x(i), x2: x(i), y1: y(Math.min(...scores)), y2: y(Math.max(...scores))}));
      }
    });

    function trace(model, style) {
      const points = model.values.slice(channels.length).map((v, i) => [x(i + channels.length), y(v)].join(','));
      const group = svg('g', {class: style}, svg('polyline', {points: points.join(' ')}));
      model.values.forEach((v, i) => group.append(svg('circle', {cx: x(i), cy: y(v), r: mini ? 2.8 : 3.8})));
      node.append(group);
    }
    const selected = modelsToPlot.find(m => m.id === picker.value);
    modelsToPlot.filter(m => m !== selected && !mini).forEach(m => trace(m, 'model-series'));
    trace(average, mode === 'avg' ? 'mean-series' : 'mean-series reference');
    if (mini || selected) trace(mini ? modelsToPlot[0] : selected, 'highlight-series');
    if (mode === 'avg') average.values.forEach((v, i) =>
      node.append(label(x(i), y(v) - 10, pct(v), {class: 'value-label', 'text-anchor': 'middle'})));

    const tip = h('div', {class: 'plot-tip', role: 'status', hidden: ''});
    let active = -1;
    function inspect(i) {
      if (i === active) return;
      active = i;
      tip.hidden = i < 0;
      if (tip.hidden) return;
      const entries = [average, ...(mini ? modelsToPlot : series)];
      tip.replaceChildren(h('strong', {}, stages[i].label),
        ...entries.map(m => h('div', {}, m.name, h('b', {}, pct(m.values[i]) + '%'))));
      tip.classList.toggle('left-tip', i >= stages.length / 2);
    }
    node.onpointermove = event => {
      const rect = node.getBoundingClientRect();
      const px = (event.clientX - rect.left) * width / rect.width;
      inspect(stages.reduce((nearest, _, i) => Math.abs(px - x(i)) < Math.abs(px - x(nearest)) ? i : nearest, 0));
    };
    node.onpointerleave = node.onblur = () => inspect(-1);
    node.onfocus = () => inspect(0);
    node.onkeydown = event => {
      if (event.key === 'Escape') inspect(-1);
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      inspect(Math.min(stages.length - 1, Math.max(0, active + (event.key === 'ArrowRight' ? 1 : -1))));
    };
    return h('div', {class: 'plot'}, node, tip);
  }

  function draw() {
    const perModel = mode === 'models';
    for (const b of modes.children) b.setAttribute('aria-pressed', b.dataset.mode === mode);
    highlight.hidden = !perModel || compact.matches;
    if (perModel && compact.matches) {
      graphic.replaceChildren(h('div', {class: 'small-multiples'},
        series.map(m => h('section', {}, h('h3', {}, m.name), chart([m], true)))));
    } else {
      graphic.replaceChildren(chart(perModel ? series : []));
    }
    note.textContent = perModel ? 'Success rate (%). The dashed line connects the seven-model averages for the cumulative conditions.'
      : 'Success rate (%). Dots show the seven-model average. Vertical lines span the lowest and highest model scores.';
  }
  compact.addEventListener('change', draw);
  draw();
}
