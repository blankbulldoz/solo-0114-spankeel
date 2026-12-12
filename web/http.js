const errors = {
  replicas_differ: '两侧进度或内容不同，交接未生效。',
  mirror_paused: '镜像派送已暂缓，请先恢复。',
  epoch_changed: '已有其他值班员切换站点，请刷新后核对。',
  settings_changed: '设置已更新，请刷新后重新发布。',
  dependency_unavailable: '存储暂不可用，请稍后重试。',
  clearance_overlap: '该范围与已有活动清场窗口相交。',
  clearance_blocked: '仍有持有标识挡住维护区段，见页面清单。',
  clearance_due: '窗口已到截止时刻，请执行截止交接。',
  clearance_not_due: '尚未到截止时刻，不能提前交接。',
  clearance_closed: '该清场窗口已交接关闭。',
  clearance_not_intact: '完整区段已无法原样承接。',
  no_aligned_extent: '没有可容纳申请的对齐区段。',
};

export async function api(path, payload) {
  const options = payload === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
  };
  const response = await fetch(`/api${path}`, options);
  const result = await response.json();
  if (!response.ok) throw new Error(errors[result.error] || `请求失败（${response.status}）`);
  return result;
}
