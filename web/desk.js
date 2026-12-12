import {api} from './http.js';
import {drawLayout} from './geometry.js';
import {drawReplicas, station} from './replicas.js';
import {bindClearanceForm, drawClearances} from './clearance.js';

const node = id => document.getElementById(id);
const names = {shelf:'层架池', deep:'深槽池'};
let pool = 'shelf', state, selection = 0, busy = false;

function notice(text, error = false) {
  const element = node('notice');
  element.hidden = !text;
  element.textContent = text;
  element.dataset.error = error;
}

async function refresh() {
  const current = ++selection;
  const selected = pool;
  const [desks, layout] = await Promise.all([api('/desk'), api(`/pools/${selected}/layout?alignment=${node('alignment').value}`)]);
  if (current !== selection) return;
  state = desks.find(item => item.pool === selected);
  drawLayout(layout);
  drawReplicas(state);
  drawClearances(state, layout, refresh);
  node('policy').value = state.policy;
  node('paused').checked = state.paused;
  node('revision').textContent = `当前版本 ${state.settings_revision}`;
  node('switch').disabled = state.paused;
}

async function run(action) {
  if (busy) return;
  busy = true;
  try { await action(); }
  catch (error) { notice(error.message, true); }
  finally { busy = false; }
}

for (const name of Object.keys(names)) node(name).onclick = () => run(async () => {
  pool = name;
  state = undefined;
  node('pool-name').textContent = names[pool];
  for (const item of Object.keys(names)) node(item).setAttribute('aria-pressed', item === pool);
  notice('');
  await refresh();
});
node('refresh').onclick = () => run(refresh);
node('alignment').onchange = () => run(refresh);
node('compare').onclick = () => run(async () => {
  const result = await api(`/pools/${pool}/compare`);
  await refresh();
  notice(result.matched ? '双站确认编号、事件摘要和活动区段一致。' : '双站尚未一致，请待镜像追平。', !result.matched);
});
node('switch').onclick = () => run(async () => {
  if (!state) return;
  const result = await api(`/pools/${pool}/switch`, {epoch:state.epoch});
  await refresh();
  notice(`已交给${station[result.active]}，路由代次 ${result.epoch}。`);
});
node('settings').onsubmit = event => {
  event.preventDefault();
  run(async () => {
    if (!state) return;
    const result = await api(`/pools/${pool}/settings`, {revision:state.settings_revision,
      policy:node('policy').value, paused:node('paused').checked});
    await refresh();
    notice(`已发布设置版本 ${result.revision}。`);
  });
};
bindClearanceForm(() => pool, refresh, text => notice(text));
run(refresh);
