/**
 * Permission rules, from the two places they can live.
 *
 * ~/.ember/settings.json  the user's own policy, for every project
 * <project>/.ember/settings.json  committed, shared with whoever clones the repo
 *
 * The project file can always tighten. It can only loosen once the user has
 * said they trust that directory — see trustProject in config.ts.
 */

import * as fs from "node:fs/promises";
import * as path from "node:path";

import { configDir, isProjectTrusted, type Config } from "./config.js";
import { mergeRules, PermissionEngine, type PermissionRules } from "./permissions.js";

export type Settings = {
  permissions?: PermissionRules;
  /** Model key to use when none is given. Overridden by --model. */
  model?: string;
};

export const PROJECT_SETTINGS_PATH = path.join(".ember", "settings.json");

async function readSettings(file: string): Promise<Settings> {
  try {
    const parsed = JSON.parse(await fs.readFile(file, "utf8")) as Settings;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export async function loadSettings(root: string): Promise<{
  user: Settings;
  project: Settings;
}> {
  const [user, project] = await Promise.all([
    readSettings(path.join(configDir(), "settings.json")),
    readSettings(path.join(root, PROJECT_SETTINGS_PATH)),
  ]);
  return { user, project };
}

export async function buildPermissionEngine(
  config: Config,
  root: string,
): Promise<{ engine: PermissionEngine; projectGrantsIgnored: boolean }> {
  const { user, project } = await loadSettings(root);
  const trusted = isProjectTrusted(config, root);

  const rules = mergeRules(user.permissions ?? {}, project.permissions ?? {}, trusted);
  const projectGrantsIgnored = !trusted && (project.permissions?.allow?.length ?? 0) > 0;

  return { engine: new PermissionEngine(rules), projectGrantsIgnored };
}
