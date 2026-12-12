from . import controls
from .db import databases
from .errors import Rejected


def update(pool, revision, policy, paused):
    with databases.connection('control') as conn:
        state = controls.get(conn, pool, lock=True)
        if state['settings_revision'] != revision:
            raise Rejected('settings_changed', revision=state['settings_revision'])
        conn.execute('UPDATE pools SET settings_revision=settings_revision+1, policy=%s, paused=%s WHERE pool=%s',
                     (policy, paused, pool))
        detail = {'revision': revision + 1, 'policy': policy, 'paused': paused}
        return {**detail, **controls.record(conn, pool, 'settings', detail)}
