{
  description = "Ember dev environment: Postgres + pgvector, Redis, FastAPI backend, Next.js frontend";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      # The service scripts rely on setsid and /proc-style process groups.
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Shared by every service script. EMBER_ROOT is exported by the shellHook.
      prelude = ''
        : "''${EMBER_ROOT:?EMBER_ROOT is not set: run this inside nix develop}"
        DEV="$EMBER_ROOT/.dev"
        RUN="$DEV/run"
        LOGS="$DEV/logs"
        mkdir -p "$RUN" "$LOGS"

        say() { printf '  %-9s %s\n' "$1" "$2"; }
        die() { printf '  %-9s %s\n' "$1" "$2" >&2; exit 1; }
        alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
        port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

        # Each long-running service is started with setsid, so its pid is also
        # its process group: stopping the group takes uvicorn's reloader or
        # Next's workers down with it.
        stop_group() {
          local pidfile=$1 name=$2 pid
          if alive "$pidfile"; then
            pid=$(cat "$pidfile")
            kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
            for _ in $(seq 1 50); do
              kill -0 "$pid" 2>/dev/null || break
              sleep 0.1
            done
            kill -KILL -- "-$pid" 2>/dev/null || true
            say "$name" "stopped"
          fi
          rm -f "$pidfile"
        }
      '';
    in
    {
      devShells = forAllSystems (pkgs:
        let
          backend = import ./nix/backend.nix { inherit pkgs prelude; };
          frontend = import ./nix/frontend.nix { inherit pkgs prelude; };

          emberctl = pkgs.writeShellApplication {
            name = "emberctl";
            runtimeInputs = [ pkgs.coreutils ];
            text = prelude + ''
              all="postgres redis backend frontend"

              svc() { "ember-$1" "$2"; }

              up() {
                svc postgres start
                svc redis start
                svc backend start
                svc frontend start
                svc backend wait || true
                svc frontend wait || true
              }

              down() {
                # Reverse order: clients before the stores they talk to.
                for s in frontend backend redis postgres; do svc "$s" stop || true; done
              }

              case "''${1:-help}" in
                up) up ;;
                down) down ;;
                status) for s in $all; do svc "$s" status; done ;;
                restart)
                  for s in ''${2:-$all}; do svc "$s" stop || true; done
                  if [ -z "''${2:-}" ]; then up; else svc "$2" start; fi
                  ;;
                eval)
                  shift
                  ember-eval "$@"
                  ;;
                logs)
                  name="''${2:-backend}"
                  [ -f "$LOGS/$name.log" ] || die "logs" "no log for '$name' (try: $all)"
                  tail -n 60 -f "$LOGS/$name.log"
                  ;;
                *)
                  cat <<'EOF'
              emberctl up                  start postgres, redis, backend, frontend
              emberctl down                stop everything
              emberctl status              what is running
              emberctl restart [service]   restart one service, or all of them
              emberctl logs [service]      follow a log (default: backend)
              emberctl eval [--misses]     run the retrieval eval (see backend/evals/retrieval)
              EOF
                  ;;
              esac
            '';
          };
        in
        {
          default = pkgs.mkShell {
            packages = backend.packages ++ frontend.packages ++ [ emberctl pkgs.curl pkgs.git ];

            env = backend.env // frontend.env;

            shellHook = ''
              export EMBER_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
              export PGHOST="$EMBER_ROOT/.dev/run"
              export LD_LIBRARY_PATH="$EMBER_PYTHON_LIBS''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
              export VIRTUAL_ENV="$EMBER_ROOT/.dev/venv"
              export PATH="$VIRTUAL_ENV/bin:$PATH"

              # Autostart only in an interactive shell. `nix develop --command X`
              # execs X, so an exit trap would never run and the services would
              # outlive it; there, use `emberctl up` / `emberctl down` yourself.
              # EMBER_NO_AUTOSTART=1 nix develop  -> tools only, nothing started.
              if [[ $- == *i* ]] && [ -z "''${EMBER_NO_AUTOSTART:-}" ]; then
                mkdir -p "$EMBER_ROOT/.dev/run"
                owner="$EMBER_ROOT/.dev/run/owner.pid"
                if [ -f "$owner" ] && kill -0 "$(cat "$owner")" 2>/dev/null; then
                  # Another terminal already started Ember; share it, and leave
                  # stopping it to that terminal.
                  echo "Ember is already running from another nix develop shell:"
                  emberctl status
                else
                  echo $$ > "$owner"
                  trap 'echo; echo "Stopping Ember..."; emberctl down; rm -f "$owner"' EXIT
                  echo "Starting Ember..."
                  emberctl up
                  echo
                  echo "  web  http://localhost:3000    api  http://127.0.0.1:8080/docs"
                  echo "  emberctl status | logs <service> | restart <service>   (exit stops everything)"
                fi
              fi
            '';
          };
        });
    };
}
