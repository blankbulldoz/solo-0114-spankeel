import {api} from './http.js';

const token = label => `${label}-${crypto.randomUUID().replaceAll('-', '')}`;
const fmt = ms => new Date(ms).toLocaleTimeString('zh-CN');

export function drawClearances(state, layout, refresh) {
  const box = document.getElementById('clearances');
  const windows = state.clearances || [];
  document.getElementById('clearance-summary').textContent = windows.length
    ? `${windows.length} 个活动清场窗口，新申请已绕开`
    : '登记后新申请绕开窗内区段，既有占用照常归还';
  box.replaceChildren(...windows.map(window => {
    const card = document.createElement('div');
    card.className = 'clearance-card';
    const head = document.createElement('p');
    head.textContent = `[${window.lo}, ${window.hi}) · ${fmt(window.start_ms)} 至 ${fmt(window.end_ms)}`;
    const meta = document.createElement('span');
    meta.textContent = `请求号 ${window.request}`;
    const actions = document.createElement('div');
    actions.className = 'actions';
    const claim = Object.assign(document.createElement('button'),
      {textContent: '承接维护区段', className: 'secondary'});
    claim.onclick = async () => {
      const result = await api(`/pools/${state.pool}/maintenance/claim`,
        {request: token('claim'), clearance: window.request, owner: 'maintenance-desk'});
      await refresh();
      return result;
    };
    const conclude = Object.assign(document.createElement('button'), {textContent: '截止交接'});
    conclude.onclick = async () => {
      const result = await api(`/pools/${state.pool}/maintenance/conclude`,
        {request: token('conclude'), clearance: window.request, owner: 'maintenance-desk'});
      await refresh();
      return result;
    };
    actions.append(claim, conclude);
    card.append(head, meta, actions);
    return card;
  }));
}

export function bindClearanceForm(poolOf, refresh, notice) {
  document.getElementById('clearance-form').onsubmit = async event => {
    event.preventDefault();
    const now = Date.now();
    const seconds = Number(document.getElementById('cl-seconds').value);
    const payload = {
      request: token('clearance'),
      lo: Number(document.getElementById('cl-lo').value),
      hi: Number(document.getElementById('cl-hi').value),
      start_ms: now,
      end_ms: now + seconds * 1000,
    };
    const result = await api(`/pools/${poolOf()}/clearances`, payload);
    await refresh();
    notice(`清场窗口 ${result.clearance.request} 已登记，[${result.clearance.lo}, ${result.clearance.hi})。`);
    return result;
  };
}
