# Frontend half of the Ember dev shell: Node, pnpm and the Next.js dev server.
{ pkgs, prelude }:

let
  nodejs = pkgs.nodejs_24 or pkgs.nodejs_22;
  # Same major as the pnpm that wrote pnpm-lock.yaml outside Nix.
  pnpm = pkgs.pnpm_11 or pkgs.pnpm_10;
  webPort = "3000";

  frontendSvc = pkgs.writeShellApplication {
    name = "ember-frontend";
    runtimeInputs = [ nodejs pnpm pkgs.coreutils pkgs.util-linux pkgs.curl ];
    text = prelude + ''
      PIDFILE="$RUN/frontend.pid"
      WEB="$EMBER_ROOT/frontend"

      # Reinstall only when the lockfile or the Node version changes.
      sync_modules() {
        local stamp want
        stamp="$DEV/frontend-modules.stamp"
        want="$(sha256sum "$WEB/pnpm-lock.yaml" | cut -d' ' -f1) ${nodejs} ${pnpm}"
        if [ -d "$WEB/node_modules" ] && [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$want" ]; then
          return 0
        fi
        say "frontend" "installing node packages..."
        # CI=1: let pnpm replace a node_modules built by another pnpm/Node
        # instead of stopping to ask.
        if ! (cd "$WEB" && CI=1 pnpm install --frozen-lockfile) >"$LOGS/pnpm.log" 2>&1; then
          tail -n 20 "$LOGS/pnpm.log" >&2
          die "frontend" "pnpm install failed, full log: .dev/logs/pnpm.log"
        fi
        echo "$want" > "$stamp"
      }

      case "''${1:-start}" in
        deps) sync_modules ;;
        start)
          if alive "$PIDFILE"; then
            say "frontend" "already running"
            exit 0
          fi
          if port_busy ${webPort}; then
            die "frontend" "port ${webPort} is taken by something else"
          fi
          sync_modules
          cd "$WEB"
          setsid pnpm run dev --port ${webPort} >"$LOGS/frontend.log" 2>&1 </dev/null &
          echo $! > "$PIDFILE"
          say "frontend" "starting on http://localhost:${webPort}"
          ;;
        wait)
          for _ in $(seq 1 60); do
            alive "$PIDFILE" || break
            if grep -q "Ready in" "$LOGS/frontend.log" 2>/dev/null; then
              say "frontend" "ready"
              exit 0
            fi
            sleep 0.5
          done
          tail -n 25 "$LOGS/frontend.log" >&2
          die "frontend" "did not come up, see: emberctl logs frontend"
          ;;
        stop) stop_group "$PIDFILE" "frontend" ;;
        status)
          if alive "$PIDFILE"; then say "frontend" "running   http://localhost:${webPort}"; else say "frontend" "stopped"; fi
          ;;
        *) die "frontend" "usage: ember-frontend start|stop|status|wait|deps" ;;
      esac
    '';
  };
in
{
  packages = [ nodejs pnpm frontendSvc ];
  env = {
    NEXT_TELEMETRY_DISABLED = "1";
  };
}
