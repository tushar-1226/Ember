# @ember-ai/core

Shared core for Ember's terminal CLI and editor extension. It knows how to talk
to an Ember backend and how to act on a project; it knows nothing about how any
of that is displayed.

## What's in here

| Module | Responsibility |
| --- | --- |
| `protocol.ts` | The `/agent/ws` wire contract, mirroring `backend/agent/client_tools.py` |
| `transport.ts` | The connection: handshake, streaming, answering the server's tool calls |
| `tools/` | The seven tools, executed against the user's real project |
| `project.ts` | Project root discovery, path confinement, ignore rules, `EMBER.md` |
| `permissions.ts` | The approval gate |
| `config.ts` | `~/.ember/config.json` — credentials and trusted projects |
| `settings.ts` | `.ember/settings.json`, user and project |
| `auth.ts` | The client half of the `ember login` device flow |

## The one thing to understand

Ember's web UI runs its coding tools inside a server-side sandbox. A terminal
can't: `read_file` has to read the user's actual file. So the server stops
executing those tools and instead asks the client to, over a WebSocket, and this
package is what answers.

That inverts where safety comes from. The server's blocklist of catastrophic
shell commands was adequate for a throwaway workspace and is nowhere near
adequate for someone's real checkout, so the primary control here is an approval
gate the user answers, with the blocklist surviving only as a last net under it.

Two invariants hold everything else up:

- **Every path goes through `resolveInProject`.** Paths arrive from the model,
  which may have read a hostile file. Confinement resolves symlinks, so a link
  inside the project that points outside is refused rather than written through.
- **A refused tool is still a result.** Declining returns an error string the
  model reads and adapts to. Leaving the server's request unanswered would hang
  the turn until its timeout, which looks like the model stalling.

## Development

```
npm install
npm run build      # tsc -> dist/
npm test           # builds, then runs the suite against dist
npm run typecheck
```

Tests run on Node's built-in runner with no test framework, against a real
temporary project on disk — the cases worth checking (a symlink that escapes, an
edit that matches twice, a command that overruns) are ones a mock would wave
through.
