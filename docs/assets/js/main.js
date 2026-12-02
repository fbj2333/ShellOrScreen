import {get, set} from './state.js';
import leaderboard from './leaderboard.js';
import ladder from './ladder.js';
import replay from './replay.js';

const tabs = [...document.querySelectorAll('.tabs button')];
let replayLoad;
let pauseReplay;
async function readData(file) {
  const response = await fetch('data/' + file, {cache: 'no-cache'});
  if (!response.ok) throw Error(response.statusText);
  return response.json();
}
function activate(tab) {
  for (const button of tabs) {
    const active = button === tab;
    button.setAttribute('aria-selected', active);
    button.tabIndex = active ? 0 : -1;
    document.getElementById(button.getAttribute('aria-controls')).hidden = !active;
  }
  const id = tab.getAttribute('aria-controls');
  set({tab: id});
  if (id === 'tasks') {
    replayLoad ??= readData('replays.json').then(data => { pauseReplay = replay(data); }).catch(error => {
      document.querySelector('#tasks').textContent = 'Replay data could not be loaded. Please reload the page.';
      console.error(error);
    });
  } else {
    pauseReplay?.();
  }
}
tabs.forEach((tab, i) => {
  tab.onclick = () => activate(tab);
  tab.onkeydown = event => {
    const next = {Home: 0, End: 2, ArrowLeft: (i + 2) % 3, ArrowRight: (i + 1) % 3}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    tabs[next].focus();
    activate(tabs[next]);
  };
});
const initialTab = get('tab', get('task') ? 'tasks' : 'leaderboard');
activate(tabs.find(tab => tab.getAttribute('aria-controls') === initialTab) ?? tabs[0]);

const theme = document.querySelector('#theme');
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
const isDark = () => document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : systemTheme.matches;
systemTheme.onchange = () => theme.setAttribute('aria-pressed', isDark());
theme.setAttribute('aria-pressed', isDark());
theme.onclick = () => {
  const value = isDark() ? 'light' : 'dark';
  document.documentElement.dataset.theme = value;
  theme.setAttribute('aria-pressed', value === 'dark');
  localStorage.setItem('sos-theme', value);
};

async function load() {
  const data = await readData('leaderboard.json');
  leaderboard(data);
  ladder(data);
  const dialog = document.querySelector('#citation');
  const bib = data.citation.bibtex;
  document.querySelector('#bibtex').textContent = bib;
  document.querySelector('#download').href = 'data:application/x-bibtex;charset=utf-8,' + encodeURIComponent(bib + '\n');
  const status = document.querySelector('#copy-status');
  document.querySelector('#cite').onclick = () => { status.textContent = ''; dialog.showModal(); };
  document.querySelector('#copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(bib);
      status.textContent = 'Copied.';
    } catch {
      status.textContent = 'Select the BibTeX above to copy it.';
    }
  };
}
load().catch(error => {
  document.querySelector('#error').hidden = false;
  console.error(error);
});
