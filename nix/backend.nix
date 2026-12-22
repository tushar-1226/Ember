# Backend half of the Ember dev shell: Postgres (with pgvector), Redis, and the
# FastAPI server. Each service gets its own `ember-<name> start|stop|status`
# script; flake.nix strings them together behind `emberctl`.
#
# All state lives under $EMBER_ROOT/.dev (gitignored): the database cluster,
# Redis's dump, the Python venv, logs and pid files. Delete that folder to start
# from a clean slate.
{ pkgs, prelude }:

let
  lib = pkgs.lib;

  python = pkgs.python312;
  postgres = pkgs.postgresql_16.withPackages (ps: [ ps.pgvector ]);

  # 5432 is left alone on purpose: a system Postgres usually lives there.
  pgPort = "5433";
  redisPort = "6379";
  apiPort = "8080";
  dbName = "memoryagent";
  dbUser = "user";
  dbPass = "password";

  # requirements.txt installs manylinux wheels (numpy, pandas, greenlet, ...)
  # that expect libstdc++ and zlib from the host. Nix's Python doesn't look in
  # /usr/lib, so point it at Nix's copies.
  pythonLibPath = lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib pkgs.zlib ];

  postgresSvc = pkgs.writeShellApplication {
    name = "ember-postgres";
    runtimeInputs = [ postgres pkgs.coreutils ];
    text = prelude + ''
      PGDATA="$DEV/postgres"

      ensure_db() {
        local q="SELECT 1 FROM pg_database WHERE datname = '${dbName}'"
        if [ "$(psql -h "$RUN" -p ${pgPort} -U ${dbUser} -d postgres -tAc "$q")" != "1" ]; then
          createdb -h "$RUN" -p ${pgPort} -U ${dbUser} ${dbName}
        fi
        PGOPTIONS="-c client_min_messages=warning" \
          psql -h "$RUN" -p ${pgPort} -U ${dbUser} -d ${dbName} -qc "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
      }

      case "''${1:-start}" in
        start)
          if [ ! -f "$PGDATA/PG_VERSION" ]; then
            say "postgres" "first run, creating a cluster in .dev/postgres"
            pwfile=$(mktemp)
            printf '%s' '${dbPass}' > "$pwfile"
            initdb -D "$PGDATA" -U ${dbUser} --pwfile="$pwfile" \
              --auth-local=trust --auth-host=scram-sha-256 >"$LOGS/postgres-init.log"
            rm -f "$pwfile"
          fi
          if pg_ctl -D "$PGDATA" status >/dev/null 2>&1; then
            say "postgres" "already running"
          else
            if port_busy ${pgPort}; then
              die "postgres" "port ${pgPort} is taken by something else"
            fi
            pg_ctl -D "$PGDATA" -l "$LOGS/postgres.log" -w \
              -o "-p ${pgPort} -k $RUN -c listen_addresses=127.0.0.1" start >/dev/null
            say "postgres" "up on 127.0.0.1:${pgPort}"
          fi
          ensure_db
          ;;
        stop)
          if pg_ctl -D "$PGDATA" status >/dev/null 2>&1; then
            pg_ctl -D "$PGDATA" -m fast -w stop >/dev/null
            say "postgres" "stopped"
          fi
          ;;
        status)
          if pg_ctl -D "$PGDATA" status >/dev/null 2>&1; then
            say "postgres" "running   127.0.0.1:${pgPort}  db=${dbName}"
          else
            say "postgres" "stopped"
          fi
          ;;
        *) die "postgres" "usage: ember-postgres start|stop|status" ;;
      esac
    '';
  };

  redisSvc = pkgs.writeShellApplication {
    name = "ember-redis";
    runtimeInputs = [ pkgs.redis pkgs.coreutils ];
    text = prelude + ''
      PIDFILE="$RUN/redis.pid"
      case "''${1:-start}" in
        start)
          if alive "$PIDFILE"; then
            say "redis" "already running"
            exit 0
          fi
          if port_busy ${redisPort}; then
            die "redis" "port ${redisPort} is taken by something else (an old Docker container?)"
          fi
          mkdir -p "$DEV/redis"
          redis-server --port ${redisPort} --bind 127.0.0.1 --dir "$DEV/redis" \
            --daemonize yes --pidfile "$PIDFILE" --logfile "$LOGS/redis.log"
          for _ in $(seq 1 50); do
            redis-cli -p ${redisPort} ping >/dev/null 2>&1 && break
            sleep 0.1
          done
          say "redis" "up on 127.0.0.1:${redisPort}"
          ;;
        stop)
          if alive "$PIDFILE"; then
            redis-cli -p ${redisPort} shutdown >/dev/null 2>&1 || kill "$(cat "$PIDFILE")"
            say "redis" "stopped"
          fi
          rm -f "$PIDFILE"
          ;;
        status)
          if alive "$PIDFILE"; then say "redis" "running   127.0.0.1:${redisPort}"; else say "redis" "stopped"; fi
          ;;
        *) die "redis" "usage: ember-redis start|stop|status" ;;
      esac
    '';
  };

  backendSvc = pkgs.writeShellApplication {
    name = "ember-backend";
    runtimeInputs = [ python pkgs.coreutils pkgs.util-linux pkgs.curl ];
    text = prelude + ''
      PIDFILE="$RUN/backend.pid"
      VENV="$DEV/venv"
      REQS="$EMBER_ROOT/backend/requirements.txt"
      export LD_LIBRARY_PATH="${pythonLibPath}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

      # Rebuild the venv when requirements.txt or the Python itself changes;
      # otherwise entering the shell costs nothing.
      sync_venv() {
        local stamp want
        stamp="$VENV/.ember-stamp"
        want="$(sha256sum "$REQS" | cut -d' ' -f1) ${python}"
        if [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$want" ]; then
          return 0
        fi
        if [ ! -x "$VENV/bin/python" ] || ! grep -qF "${python}" "$VENV/pyvenv.cfg" 2>/dev/null; then
          rm -rf "$VENV"
          python -m venv "$VENV"
        fi
        say "backend" "installing Python packages (first time takes a few minutes)..."
        if ! "$VENV/bin/pip" install --disable-pip-version-check -q -r "$REQS" >"$LOGS/pip.log" 2>&1; then
          tail -n 20 "$LOGS/pip.log" >&2
          die "backend" "pip install failed, full log: .dev/logs/pip.log"
        fi
        echo "$want" > "$stamp"
      }

      case "''${1:-start}" in
        venv) sync_venv ;;
        start)
          if alive "$PIDFILE"; then
            say "backend" "already running"
            exit 0
          fi
          if port_busy ${apiPort}; then
            die "backend" "port ${apiPort} is taken by something else"
          fi
          sync_venv
          cd "$EMBER_ROOT/backend"
          setsid "$VENV/bin/uvicorn" main:app --reload --host 127.0.0.1 --port ${apiPort} \
            >"$LOGS/backend.log" 2>&1 </dev/null &
          echo $! > "$PIDFILE"
          say "backend" "starting on http://127.0.0.1:${apiPort}"
          ;;
        wait)
          # Importing LangGraph and friends takes a while; give it a minute.
          for _ in $(seq 1 120); do
            alive "$PIDFILE" || break
            if [ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:${apiPort}/docs)" != "000" ]; then
              say "backend" "ready"
              exit 0
            fi
            sleep 0.5
          done
          tail -n 25 "$LOGS/backend.log" >&2
          die "backend" "did not come up, see: emberctl logs backend"
          ;;
        stop) stop_group "$PIDFILE" "backend" ;;
        status)
          if alive "$PIDFILE"; then say "backend" "running   http://127.0.0.1:${apiPort}"; else say "backend" "stopped"; fi
          ;;
        *) die "backend" "usage: ember-backend start|stop|status|wait|venv" ;;
      esac
    '';
  };

  # Retrieval eval (backend/evals/retrieval). Needs only Postgres; if it wasn't
  # running, it is started for the eval and stopped again afterwards.
  evalSvc = pkgs.writeShellApplication {
    name = "ember-eval";
    runtimeInputs = [ postgresSvc backendSvc pkgs.coreutils pkgs.gnugrep ];
    # The shared prelude defines helpers this script doesn't need.
    excludeShellChecks = [ "SC2329" ];
    text = prelude + ''
      export LD_LIBRARY_PATH="${pythonLibPath}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
      ember-backend venv
      started=""
      if ! ember-postgres status | grep -q running; then
        ember-postgres start
        started=1
      fi
      status=0
      (cd "$EMBER_ROOT/backend" && "$DEV/venv/bin/python" -m evals.retrieval.run "$@") || status=$?
      if [ -n "$started" ]; then ember-postgres stop; fi
      exit "$status"
    '';
  };
in
{
  packages = [ python postgres pkgs.redis postgresSvc redisSvc backendSvc evalSvc ];

  # Static environment for the shell. PGHOST is set in the shellHook because it
  # depends on where the repo is checked out.
  env = {
    POSTGRES_URL = "postgresql://${dbUser}:${dbPass}@127.0.0.1:${pgPort}/${dbName}";
    REDIS_URL = "redis://127.0.0.1:${redisPort}/0";
    PGPORT = pgPort;
    PGUSER = dbUser;
    PGDATABASE = dbName;
    PYTHONUNBUFFERED = "1";
    EMBER_PYTHON_LIBS = pythonLibPath;
  };
}
