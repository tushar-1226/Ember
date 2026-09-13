/**
 * @ember-ai/core — everything the terminal CLI and the editor extension share.
 *
 * The split is deliberate: this package knows how to talk to Ember and how to
 * act on a project, and nothing about how any of it is displayed. Two front
 * ends over one core beats two implementations that drift.
 */

export * from "./protocol.js";
export * from "./project.js";
export * from "./permissions.js";
export * from "./config.js";
export * from "./settings.js";
export * from "./auth.js";
export * from "./transport.js";
export * from "./tools/index.js";
export * from "./tools/host.js";
export { MAX_READ_CHARS } from "./tools/fs.js";
export { DEFAULT_TIMEOUT_MS, MAX_OUTPUT_CHARS } from "./tools/shell.js";
