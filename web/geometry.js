const number = value => value.toLocaleString('zh-CN');

export function drawLayout(layout) {
  const map = document.querySelector('#map');
  const windows = (layout.clearances || []).map(window => ({...window, phase: 'clearance'}));
  const ranges = [...layout.gaps.map(gap => ({...gap, phase:'free'})), ...layout.extents, ...windows];
  const description = {free:'可用', held:'暂留', committed:'已确认', maintenance:'维护占用', clearance:'清场窗口'};
  map.replaceChildren(...ranges.sort((a,b) => a.lo - b.lo || (b.phase === 'clearance' ? 1 : -1)).map(range => {
    const segment = document.createElement('span');
    segment.className = range.phase;
    segment.style.width = `${(range.hi - range.lo) / layout.capacity * 100}%`;
    segment.title = `[${range.lo}, ${range.hi}) · ${description[range.phase]}`;
    return segment;
  }));
  map.setAttribute('aria-label', `区段分布，${layout.extents.length} 个活动区段，${layout.free} 个可用单元`);
  for (const [id, value] of Object.entries({free:layout.free, largest:layout.largest_aligned,
    sequence:layout.sequence, 'map-end':layout.capacity})) {
    document.getElementById(id).textContent = number(value);
  }
  document.getElementById('capacity').textContent = `容量 ${number(layout.capacity)} 单元 · 半开区间`;
}
