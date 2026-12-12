export const station = {flint: '燧石站', mica: '云母站'};
const actions = {switch: '交接', settings: '发布设置', replay: '重发事件', booking: '换站预约'};

export function drawReplicas(state) {
  const sites = Object.entries(state.replicas).map(([site, replica]) => {
    const card = document.createElement('div');
    const name = document.createElement('p');
    const count = document.createElement('strong');
    card.className = 'site';
    card.dataset.active = site === state.active;
    name.textContent = `${station[site]} · ${site === state.active ? '当班' : '候补'}`;
    count.textContent = replica.sequence;
    count.title = `事件确认号 · 已识别 ${replica.replays} 次重投`;
    card.append(name, count);
    return card;
  });
  document.getElementById('sites').replaceChildren(...sites);
  document.getElementById('epoch').textContent = `路由代次 ${state.epoch}`;
  document.getElementById('mirror').textContent = state.paused ? '镜像暂缓' : state.matched ? '双站一致' : '候补追赶中';
  const rows = state.operations.map(event => {
    const row = document.createElement('li');
    const date = new Date(event.occurred).toLocaleTimeString('zh-CN');
    const detail = event.action === 'switch' ? `${station[event.details.from]} → ${station[event.details.active]}`
      : event.action === 'settings' ? `版本 ${event.details.revision}`
      : event.action === 'booking' ? `#${event.details.booking} ${event.details.status}${event.details.reason ? ` · ${event.details.reason}` : ''}`
      : `确认号 ${event.details.sequence}`;
    row.textContent = `${date} · ${actions[event.action]} · ${detail}`;
    return row;
  });
  if (!rows.length) rows.push(Object.assign(document.createElement('li'), {textContent:'此池还没有值班操作。'}));
  document.getElementById('logs').replaceChildren(...rows);
}
