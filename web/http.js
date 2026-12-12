const errors = {
  replicas_differ: '两侧进度或内容不同，交接未生效。',
  mirror_paused: '镜像派送已暂缓，请先恢复。',
  epoch_changed: '已有其他值班员切换站点，请刷新后核对。',
  settings_changed: '设置已更新，请刷新后重新发布。',
  dependency_unavailable: '存储暂不可用，请稍后重试。',
  no_group_extent: '整组放不进当前布局，未写入任何一支。',
  request_payload_conflict: '同一请求号的内容不一致，已拒绝。',
  no_aligned_extent: '没有满足对齐的空隙。',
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
