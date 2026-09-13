# Ember for VS Code

A coding agent that remembers.

Ember keeps long-term memory of your work across sessions, so what you tell it
today is still true next week — in the editor, in the terminal, or in the web
app. They share one memory and one conversation history.

## Getting started

1. Install the extension.
2. Run **Ember: Sign In** from the command palette and confirm the code in your
   browser.
3. Open the Ember panel in the activity bar and ask it something.

You'll need an Ember backend. If you're running one locally it's found
automatically; otherwise set `ember.apiUrl`.

## What it does differently

**Edits land in your undo stack.** Ember's changes go through VS Code's own
document and edit APIs, not straight to disk. That means ctrl-z works on them,
they show up in your open buffers rather than behind them, and a file you're
part-way through editing is read as you have it — not as it was last saved.

**Changes are shown as a diff before they happen.** Not a summary of a change
in a dialog, the real diff in VS Code's own viewer, with your syntax
highlighting and your settings.

**It asks before it changes anything.** Reading is free; writing a file or
running a command asks first. A short list of catastrophic commands is refused
outright and never reaches a prompt.

**It remembers.** Replies say which memories they drew on. That's the part a
generic assistant can't do.

## Commands

| Command | What it does |
| --- | --- |
| Ember: Open Chat | Focus the panel |
| Ember: Ask About Selection | Ask about the selected code (`ctrl+shift+E`) |
| Ember: Sign In / Sign Out | Manage this machine's credential |
| Ember: Trust This Workspace's Settings | Let `.ember/settings.json` grant permissions |

## Settings

| Setting | What it does |
| --- | --- |
| `ember.apiUrl` | Backend URL. Empty uses `~/.ember/config.json`. |
| `ember.model` | Model key. Empty uses the backend's default. |

## Files it reads

| Path | What it is |
| --- | --- |
| `EMBER.md` | Standing instructions for this project, committed with it |
| `.ember/settings.json` | Permission rules, committed with the repo |
| `~/.ember/config.json` | This machine's credential, shared with the CLI |

A project's settings file can always *tighten* permissions. It can only widen
them after you run **Ember: Trust This Workspace's Settings** — otherwise
cloning a repository would be enough to grant its settings file whatever it
asked for.

## Also available as a CLI

```
npm install -g @ember-ai/cli
ember
```

Same agent, same memory, same permission rules.
