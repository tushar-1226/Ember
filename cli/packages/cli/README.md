# @ember-ai/cli

Ember in your terminal.

```
npm install -g @ember-ai/cli
ember login
cd your-project
ember
```

The binary is `ember`, with `embr` as an alias for anyone who already has
Ember.js installed — that project owns `ember-cli` on npm and an `ember` binary
of its own, which is also why this package is scoped.

## Usage

```
ember                          start a session in this directory
ember "fix the failing test"   start a session and ask straight away
ember -p "summarize src/"      print one reply and exit
ember threads                  list recent conversations
ember --resume <id>            continue one of them
ember login                    connect this machine to your account
ember logout                   forget the credential on this machine
```

`-p` is for pipes, scripts and CI. The reply goes to stdout and nothing else
does, so `ember -p "…" > out.md` gets exactly the reply; commentary goes to
stderr where it can be discarded separately.

In a session: `esc` interrupts the current turn, `ctrl-c` interrupts and then
leaves, and `/help` lists the slash commands.

## What makes it Ember

The memory is the point. A terminal session writes to the same memory the web
app reads, so what you tell Ember at the command line is still true tomorrow in
a browser, and a conversation started in one can be picked up in the other.

| Command | What it's for |
| --- | --- |
| `/memory` | What the last answer actually drew on |
| `/search <query>` | Everything Ember has learned about you, by meaning |
| `/loops` | What you said you'd do and haven't; `/loops done 2` closes one |
| `/nudge helpful\|not-now\|forget` | Answer the nudge you were greeted with |
| `/threads`, `/resume <id>` | Move between conversations mid-session |

Nudges are reinforcement, not notifications: `helpful` strengthens the memory
behind one, `forget` releases it so decay prunes it. Answering honestly is what
keeps the next nudge worth reading.

### Asking the past

```
ember --as-of 2026-01-15 "what did you think I was working on?"
```

Because revisions supersede rather than overwrite, Ember can answer as it stood
on a past day: retrieval excludes anything learned since, and the model is told
not to speak as though it knows the present. The status line says `as of
2026-01-15` for as long as that holds, because it changes what every answer
means.

## Files it reads

| Path | What it is |
| --- | --- |
| `EMBER.md` | Standing instructions for this project, committed with it |
| `.ember/settings.json` | Permission rules, committed with the repo |
| `~/.ember/config.json` | This machine's credential — mode 600, never committed |
| `~/.ember/settings.json` | Your own permission rules, for every project |

A project's settings file can always *tighten* permissions. It can only widen
them once you've run `/trust` in that directory — otherwise cloning a repository
would be enough to grant its settings file whatever it asked for.

## Approvals

Reading is allowed by default. Anything that writes a file or runs a command
asks first, showing the diff or the exact command line — a prompt that only says
"write to src/app.ts?" trains people to press `y`, which is worse than no gate
at all.

Answer `y` to run it once, `a` to stop asking for that exact call this session,
or `n` to decline. Declining is not an error: the model is told you said no, and
asked what you'd prefer.

A short list of catastrophic commands is refused outright and never reaches the
prompt. Under `-p`, where there is nobody to ask, anything requiring approval is
declined unless you pass `--yes`.

## Environment

| Variable | Effect |
| --- | --- |
| `EMBER_API_URL` | Point at a different backend (default `http://localhost:8080`) |
| `EMBER_API_KEY` | Use this credential instead of the stored one, for CI |
| `EMBER_CONFIG_DIR` | Move `~/.ember` somewhere else |

Environment variables win over the config file, and are never written back to
it — otherwise a one-off override would outlive the shell that set it.

## Development

```
npm install          # from cli/, installs both packages
npm run build
npm test
```

The end-to-end tests run the real binary against a real project on disk, with a
hand-written WebSocket server standing in for the backend. The Python backend
would need Postgres and a live model, and neither would make the parts under
test any more real.
