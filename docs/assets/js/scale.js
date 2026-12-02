import {h, svg} from './dom.js';

export const pct = value => value.toFixed(1);
export const linear = (d0, d1, r0, r1) => value => r0 + (r1 - r0) * (value - d0) / (d1 - d0);
export const label = (x, y, text, attrs = {}) => svg('text', {x, y, ...attrs}, text);
export function chartTable(caption, headings, rows) {
  return h('div', {class: 'result-table-wrap'}, h('table', {class: 'result-table'},
    h('caption', {class: 'visually-hidden'}, caption),
    h('thead', {}, h('tr', {}, headings.map(t => h('th', {scope: 'col'}, t)))),
    h('tbody', {}, rows.map(row => h('tr', {},
      h('th', {scope: 'row'}, row[0]), row.slice(1).map(t => h('td', {}, t)))))));
}
export function tableSwitch(plot, table, initial, change) {
  const button = h('button', {type: 'button'});
  function show(asTable) {
    button.textContent = asTable ? 'Show as chart' : 'Show as table';
    button.setAttribute('aria-pressed', String(asTable));
    plot.hidden = asTable;
    table.hidden = !asTable;
  }
  show(initial);
  button.addEventListener('click', () => {
    show(!plot.hidden);
    change(plot.hidden);
  });
  return button;
}
