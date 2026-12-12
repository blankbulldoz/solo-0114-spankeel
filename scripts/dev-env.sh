# User-space replacement for docker compose topology (no root / no docker).
# Usage: source scripts/dev-env.sh [start|stop|status]
ENV_DIR=/tmp/spankeel-env
RUN_DIR=/tmp/spankeel-run
export PATH="$ENV_DIR/bin:$PATH"
PG_HOST=127.0.0.1
PORTS="control:15432 flint:15433 mica:15434"

pg_start() {
  local name=$1 port=$2
  local data=$RUN_DIR/pg-$name
  if [ ! -d "$data" ]; then
    initdb -D "$data" -U keel --auth=trust --no-locale --encoding=UTF8 >/dev/null
    {
      echo "listen_addresses = '$PG_HOST'"
      echo "port = $port"
      echo "unix_socket_directories = '$RUN_DIR'"
      echo "fsync = off"
      echo "synchronous_commit = off"
    } >> "$data/postgresql.conf"
    pg_ctl -D "$data" -l "$RUN_DIR/pg-$name.log" -w start >/dev/null
    createdb -h $PG_HOST -p "$port" -U keel keel
    psql -h $PG_HOST -p "$port" -U keel -d keel -c \
      "ALTER USER keel PASSWORD 'local-keel'" >/dev/null
  else
    pg_ctl -D "$data" -l "$RUN_DIR/pg-$name.log" -w start >/dev/null
  fi
}

start_all() {
  mkdir -p "$RUN_DIR"
  for item in $PORTS; do
    name=${item%%:*}; port=${item##*:}
    pg_start "$name" "$port"
  done
  if [ ! -f "$RUN_DIR/redis.pid" ] || ! kill -0 "$(cat "$RUN_DIR/redis.pid")" 2>/dev/null; then
    redis-server --daemonize yes --dir "$RUN_DIR" --pidfile "$RUN_DIR/redis.pid" \
      --port 16379 --bind 127.0.0.1 --appendonly yes --appendfsync always >/dev/null
  fi
  export KEEL_CONTROL="postgresql://keel:local-keel@$PG_HOST:15432/keel"
  export KEEL_FLINT="postgresql://keel:local-keel@$PG_HOST:15433/keel"
  export KEEL_MICA="postgresql://keel:local-keel@$PG_HOST:15434/keel"
  export KEEL_REDIS="redis://127.0.0.1:16379/0"
}

stop_all() {
  pkill -f 'uvicorn keel.app' 2>/dev/null
  pkill -f 'keel.mirror' 2>/dev/null
  for item in $PORTS; do
    name=${item%%:*}
    [ -d "$RUN_DIR/pg-$name" ] && pg_ctl -D "$RUN_DIR/pg-$name" stop -m fast >/dev/null 2>&1
  done
  [ -f "$RUN_DIR/redis.pid" ] && redis-cli -p 16379 shutdown nosave 2>/dev/null
}

case "${1:-start}" in
  start) start_all ;;
  stop) stop_all ;;
  status)
    for item in $PORTS; do
      name=${item%%:*}; port=${item##*:}
      pg_isready -h $PG_HOST -p "$port" -U keel
    done
    redis-cli -p 16379 ping ;;
esac
