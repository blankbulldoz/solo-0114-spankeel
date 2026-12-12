const states = {
  pending: '等待追平',
  switched: '已换站',
  cancelled: '已撤销',
  expired: '已到期',
  superseded: '已结束',
};
const reasons = {
  candidate_caught_up: '两侧追平，按预约交权',
  deadline_passed: '截止时刻已过，未换站',
  operator: '值班员撤销',
  manual_switch: '有人先手动换站',
  epoch_changed: '路由代次已被他人推进',
};

const moment = value => new Date(value).toLocaleString('zh-CN', {hour12: false});
const label = booking => states[booking.status] || booking.status;
const reason = booking => booking.reason ? reasons[booking.reason] || booking.reason : '—';

export function drawBooking(state) {
  const booking = state.booking;
  const badge = document.getElementById('booking-state');
  const card = document.getElementById('booking-card');
  const summary = document.getElementById('booking-summary');
  const submit = document.getElementById('booking-submit');
  const cancel = document.getElementById('booking-cancel');
  if (!booking) {
    badge.textContent = '未预约';
    badge.dataset.state = '';
    summary.textContent = '提交后按截止时刻自动交权，期间照常值守。';
    card.hidden = true;
    submit.disabled = false;
    cancel.disabled = true;
    return;
  }
  badge.textContent = label(booking);
  badge.dataset.state = booking.status;
  submit.disabled = booking.status === 'pending';
  cancel.disabled = booking.status !== 'pending';
  summary.textContent = booking.status === 'pending'
    ? `预约 #${booking.booking} · 截止 ${moment(booking.deadline)}`
    : `最近一次预约 #${booking.booking} · ${label(booking)}`;
  const rows = [
    ['预约号', `#${booking.booking}`],
    ['状态', label(booking)],
    ['原因', reason(booking)],
    ['预约代次', booking.epoch],
    ['实际推进', booking.status === 'switched' ? `→ ${booking.switched_epoch}`
      : booking.reason === 'manual_switch' ? `→ ${booking.switched_epoch}（手动）` : '未推进'],
    ['确认编号', booking.sequence ?? '—'],
    ['最早开始', moment(booking.not_before)],
    ['截止时刻', moment(booking.deadline)],
    ['结束时间', booking.resolved ? moment(booking.resolved) : '进行中'],
    ['事由', booking.detail?.note || '—'],
  ];
  if (booking.detail?.sites) {
    rows.push(['交接认可进度', Object.entries(booking.detail.sites)
      .map(([site, value]) => `${site} ${value.sequence}`).join(' · ')]);
  }
  card.hidden = false;
  card.replaceChildren(...rows.map(([term, value]) => {
    const row = document.createElement('dl');
    const dt = document.createElement('dt');
    const dd = document.createElement('dd');
    dt.textContent = term;
    dd.textContent = value;
    row.append(dt, dd);
    return row;
  }));
}
