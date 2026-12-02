import {h} from './dom.js';
import {get, set} from './state.js';

function button(label, action, attrs = {}) {
  const node = h('button', attrs, label);
  node.onclick = action;
  return node;
}

export default function replay({cases}) {
  const root = document.querySelector('#tasks');
  const lightbox = document.querySelector('#lightbox');
  let task = cases.find(item => item.instance_id === get('task')) ?? cases[0];
  let moment = 0;
  let timer;
  const previous = button('Previous', () => seek(moment - 1));
  const next = button('Next', () => seek(moment + 1));
  const play = button('Play', () => {
    if (timer) return pause();
    if (moment === task.moments.length - 1) seek(0);
    play.textContent = 'Pause';
    timer = setInterval(() => {
      moment++;
      drawMoment();
      if (next.disabled) pause();
    }, 3200);
  });

  function pause() {
    clearInterval(timer);
    timer = undefined;
    play.textContent = 'Play';
  }
  function seek(index) {
    pause();
    moment = index;
    drawMoment();
  }
  function panel(side, verdict) {
    const model = h('h2');
    const call = h('span');
    const image = h('img', {width: 1440, height: 810});
    const unchanged = h('figcaption', {}, 'Desktop unchanged — shell action');
    const enlarge = button(image, () => {
      pause();
      lightbox.querySelector('h2').textContent = model.textContent + ' · ' + task.moments[moment].title;
      const full = lightbox.querySelector('img');
      full.src = image.src;
      full.alt = image.alt;
      lightbox.showModal();
      full.parentElement.scrollTo(0, 0);
    }, {class: 'frame', 'aria-haspopup': 'dialog'});
    const tool = h('span');
    const action = h('code');
    const observation = h('p');
    const outcome = h('p', {class: 'outcome'});
    const article = h('article', {'data-run': side},
      h('div', {class: 'run-heading'}, h('strong', {}, verdict), model, call),
      h('figure', {}, enlarge, unchanged), h('p', {class: 'recorded-action'}, tool, action), observation, outcome);
    panels.append(article);

    return () => {
      const run = task[side];
      const event = task.moments[moment][side];
      const frame = event.frame ?? task.moments.slice(0, moment).findLast(step => step[side].frame)[side].frame;
      model.textContent = run.label;
      call.textContent = 'Call ' + event.call + ' of ' + run.calls;
      enlarge.setAttribute('aria-label', 'Enlarge screenshot of ' + run.label + ' at call ' + event.call);
      if (image.getAttribute('src') !== frame.src) image.src = frame.src;
      image.alt = frame.alt;
      unchanged.hidden = event.frame !== null;
      unchanged.textContent = event.tool === 'done' ? 'Final desktop view' : 'Desktop unchanged — shell action';
      tool.textContent = event.tool;
      action.textContent = event.action;
      observation.textContent = event.observation;
      outcome.hidden = moment !== task.moments.length - 1;
      outcome.textContent = run.outcome;
    };
  }

  const casesBar = h('div', {class: 'case-list', role: 'group', 'aria-label': 'Replay case'},
    cases.map(item => button(item.title, () => choose(item))));
  const request = h('blockquote');
  const context = h('p', {class: 'case-context'});
  const steps = h('div', {class: 'moments', role: 'group', 'aria-label': 'Replay moments'});
  const runSwitch = h('div', {class: 'run-switch', role: 'group', 'aria-label': 'Displayed run'});
  const panels = h('div', {class: 'run-panels', 'data-visible': 'failed'});
  const runs = [['failed', 'Failed'], ['passed', 'Passed']];
  const updatePanels = runs.map(([side, verdict]) => {
    const toggle = button(verdict + ' run', () => {
      panels.dataset.visible = side;
      for (const b of runSwitch.children) b.setAttribute('aria-pressed', b === toggle);
    }, {'aria-pressed': side === 'failed'});
    runSwitch.append(toggle);
    return panel(side, verdict);
  });
  root.append(casesBar, request, context, h('div', {class: 'playback'},
    h('div', {class: 'transport'}, previous, play, next), steps), runSwitch, panels);

  function drawMoment() {
    previous.disabled = moment === 0;
    next.disabled = moment === task.moments.length - 1;
    Array.from(steps.children).forEach((step, i) => step.setAttribute('aria-current', i === moment ? 'step' : 'false'));
    updatePanels.forEach(update => update());
  }
  function choose(item) {
    task = item;
    set({task: task.instance_id});
    Array.from(casesBar.children).forEach((b, i) => b.setAttribute('aria-pressed', cases[i] === task));
    request.textContent = task.request;
    context.textContent = task.group + ' · ' + task.template;
    steps.replaceChildren(...task.moments.map((step, i) => button((i + 1) + '. ' + step.title, () => seek(i))));
    seek(0);
  }
  choose(task);
  document.addEventListener('visibilitychange', () => { if (document.hidden) pause(); });
  window.addEventListener('pagehide', pause);
  return pause;
}
