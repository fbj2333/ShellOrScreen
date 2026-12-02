import {h} from './dom.js';
import {get, set} from './state.js';
import {pct} from './scale.js';

export default function leaderboard(data) {
  const rows = data.leaderboard;
  const models = new Map(data.models.map(model => [model.id, model]));
  const metrics = [
    {id: 'overall', label: 'Overall (%)'}, {id: 'step_weighted', label: 'SWS'},
    ...data.groups.map(group => ({id: group.id, label: group.label.replace(' and ', ' & '), count: group.n_tasks}))
  ];
  const columns = [{id: 'rank', label: 'Rank'}, ...metrics];
  const value = (row, key) => key === 'rank' ? row.rank : (row[key] ?? row.groups[key]).pct;
  const best = Object.fromEntries(metrics.map(({id}) => [id, Math.max(...rows.map(row => value(row, id)))]));
  let sort = columns.find(col => col.id === get('sort'))?.id ?? 'overall';
  let dir = get('dir') === 'asc' ? 'asc' : 'desc';

  const input = h('input', {type: 'search', placeholder: 'Search models', 'aria-label': 'Search models'});
  input.value = get('q');
  const status = h('output', {'aria-live': 'polite'});
  const select = h('select');
  for (const col of columns) {
    for (const order of ['desc', 'asc']) {
      select.append(h('option', {value: col.id + '/' + order}, col.label + (order === 'asc' ? ' ↑' : ' ↓')));
    }
  }
  function sortBy(key, order) {
    sort = key;
    dir = order;
    set({sort, dir});
    render();
  }
  select.onchange = () => sortBy(...select.value.split('/'));
  input.oninput = () => { set({q: input.value}); render(); };
  const results = h('div');
  document.querySelector('#leaderboard').append(
    h('div', {class: 'results-tools'}, input, status, h('label', {class: 'mobile-sort'}, 'Sort by ', select)),
    results, h('p', {class: 'caption'}, 'Success rate (%) is the share of tasks passed overall or within a group. ' +
      'Step-weighted success (SWS) is 100 times the mean run score across all 207 tasks, with 0 for failure and min(1, reference operations / model operations) for success.'));

  function heading(col) {
    const active = sort === col.id;
    const title = col.count ? col.label + ' (' + col.count + ')' : col.label;
    const button = h('button', {id: 'sort-' + col.id}, title,
      h('span', {'aria-hidden': 'true'}, active ? (dir === 'desc' ? ' ↓' : ' ↑') : ' ↕'));
    button.onclick = () => {
      sortBy(col.id, active ? (dir === 'desc' ? 'asc' : 'desc') : (col.id === 'rank' ? 'asc' : 'desc'));
      document.getElementById(button.id).focus();
    };
    const th = h('th', {scope: 'col'}, button);
    if (active) th.setAttribute('aria-sort', dir === 'asc' ? 'ascending' : 'descending');
    return th;
  }
  function score(row, id) {
    const n = value(row, id);
    return n === best[id] ? h('strong', {title: 'Best in column'}, pct(n)) : pct(n);
  }
  function render() {
    const query = input.value.trim().toLowerCase();
    const filtered = rows.filter(row => {
      const model = models.get(row.model_id);
      return [model.name, ...model.aliases].some(name => name.toLowerCase().includes(query));
    }).sort((a, b) => (value(a, sort) - value(b, sort)) * (dir === 'asc' ? 1 : -1) || a.rank - b.rank);
    select.value = sort + '/' + dir;
    status.textContent = query ? filtered.length + (filtered.length === 1 ? ' model' : ' models') : '';
    if (!filtered.length) {
      results.replaceChildren(h('p', {}, 'No models match “' + input.value + '”.'));
      return;
    }
    const body = h('tbody');
    const cards = h('ol', {class: 'ranking-cards', 'aria-label': 'Leaderboard'});
    for (const row of filtered) {
      const name = models.get(row.model_id).name;
      body.append(h('tr', {}, h('td', {}, row.rank), h('th', {scope: 'row'}, name),
        metrics.map(({id}) => h('td', {}, score(row, id)))));
      cards.append(h('li', {}, h('h3', {}, '#' + row.rank + ' · ' + name),
        h('dl', {}, metrics.map(({id, label}) => h('div', {}, h('dt', {}, label), h('dd', {}, score(row, id)))))));
    }
    results.replaceChildren(h('div', {class: 'ranking-wrap'}, h('table', {class: 'ranking-table', 'aria-label': 'Leaderboard'},
      h('thead', {}, h('tr', {}, heading(columns[0]), h('th', {scope: 'col'}, 'Model'), metrics.map(heading))), body)), cards);
  }
  render();
}
