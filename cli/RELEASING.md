# Releasing

Three artifacts ship from this workspace:

| Package | Registry | Name |
| --- | --- | --- |
| `packages/core` | npm | `@ember-ai/core` |
| `packages/cli` | npm | `@ember-ai/cli` |
| `packages/vscode` | VS Code Marketplace | `ember-ai.ember` |

## Before the first release

Both names have to be claimed, and neither can be done from here.

1. **npm scope.** Create the `@ember-ai` organization at
   <https://www.npmjs.com/org/create>, or change the scope in all three
   `package.json` files to one you already own. `@ember-ai/cli` was unclaimed as
   of 2026-09-13; the scope itself may not be.
2. **Marketplace publisher.** Create the publisher id `ember-ai` at
   <https://marketplace.visualstudio.com/manage>, then a Personal Access Token
   with **Marketplace: Manage** scope from Azure DevOps. The `publisher` field
   in `packages/vscode/package.json` must match the id exactly.

The binary is `ember`, with `embr` as an alias. Ember.js owns `ember-cli` on npm
and ships an `ember` binary of its own, which is why this package is scoped and
why the alias exists.

## Cutting a release

Order matters: `@ember-ai/cli` depends on `@ember-ai/core` by semver range, so
core has to exist on the registry first.

```bash
cd cli
npm test                       # 177 checks; nothing ships red

# 1. Version all three together. They share a changelog and a protocol
#    version, so staggered numbers would only create questions.
npm version 0.1.1 --workspaces --include-workspace-root

# 2. Core first.
npm publish --workspace @ember-ai/core

# 3. Then the CLI, which now resolves core from the registry.
npm publish --workspace @ember-ai/cli

# 4. The extension bundles core, so it has no ordering constraint.
cd packages/vscode
npm run package                # produces ember-<version>.vsix
npx vsce publish --no-dependencies
```

`prepublishOnly` rebuilds and runs the tests on both npm packages, so a stale
`dist/` can't ship even if someone skips step 0.

## Verifying a release

```bash
npm view @ember-ai/cli version
npx --yes @ember-ai/cli@latest --version      # installs from the registry
npx --yes @ember-ai/cli@latest --help
```

For the extension, install the `.vsix` locally before publishing:

```bash
code --install-extension packages/vscode/ember-0.1.0.vsix
```

## Versioning

The three packages share a version number. Separately, `PROTOCOL_VERSION` in
`packages/core/src/protocol.ts` describes the wire contract with the backend and
moves on its own: the server refuses a connection whose protocol doesn't match,
so bumping it is a coordinated change with `backend/agent/client_tools.py` and
strands every older client until they update. Add a tool without changing the
contract's shape and it stays put — a client that doesn't implement a new tool
is told so on connect (`contractGap`) rather than being cut off.

## Before publishing 0.1.0, read this

The default backend is `http://localhost:8080`. Anyone who installs from the
registry and runs `ember` without an Ember backend of their own gets a
connection error, which is an unkind first experience for a package on a public
registry.

Either host a backend and set the default `apiUrl` in
`packages/core/src/config.ts` before publishing, or publish under a
pre-release tag so it isn't what `npm install` hands people:

```bash
npm publish --workspace @ember-ai/core --tag next
npm publish --workspace @ember-ai/cli --tag next
```
