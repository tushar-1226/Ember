/**
 * Where a machine keeps its Ember credentials and preferences.
 *
 * ~/.ember/config.json holds an API key, which is a full-access credential, so
 * the directory and the file are created with restrictive modes and rewritten
 * atomically. Environment variables win over the file, which is what makes CI
 * and one-off overrides possible without touching anything on disk.
 */

import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";

export const DEFAULT_API_URL = "http://localhost:8080";

export type Config = {
  apiUrl: string;
  apiKey?: string;
  userId?: string;
  defaultModel?: string;
  /**
   * Projects whose committed .ember/settings.json may grant permissions.
   * Cloning a repository must not be enough to widen what the agent can do, so
   * a project's allow rules are inert until its directory appears here.
   */
  trustedProjects?: string[];
};

export function configDir(): string {
  return process.env.EMBER_CONFIG_DIR ?? path.join(os.homedir(), ".ember");
}

export function configPath(): string {
  return path.join(configDir(), "config.json");
}

function fromEnvironment(config: Config): Config {
  const merged = { ...config };
  if (process.env.EMBER_API_URL) merged.apiUrl = process.env.EMBER_API_URL;
  if (process.env.EMBER_API_KEY) merged.apiKey = process.env.EMBER_API_KEY;
  merged.apiUrl = merged.apiUrl.replace(/\/+$/, "");
  return merged;
}

export async function loadConfig(): Promise<Config> {
  let stored: Partial<Config> = {};
  try {
    stored = JSON.parse(await fs.readFile(configPath(), "utf8")) as Partial<Config>;
  } catch {
    // No config yet, or an unreadable one. Either way, start from defaults —
    // a corrupt file shouldn't make the CLI refuse to run `ember login`.
  }
  return fromEnvironment({ apiUrl: DEFAULT_API_URL, ...stored });
}

export async function saveConfig(config: Config): Promise<void> {
  const dir = configDir();
  await fs.mkdir(dir, { recursive: true, mode: 0o700 });

  // Don't write back values that only came from the environment — they'd
  // outlive the shell that set them and quietly become the new default.
  const toStore: Config = { ...config };
  if (process.env.EMBER_API_KEY && toStore.apiKey === process.env.EMBER_API_KEY) {
    delete toStore.apiKey;
  }
  if (process.env.EMBER_API_URL && toStore.apiUrl === process.env.EMBER_API_URL.replace(/\/+$/, "")) {
    toStore.apiUrl = DEFAULT_API_URL;
  }

  // Write-then-rename so an interrupted write can't leave a half-file where a
  // credential used to be.
  const target = configPath();
  const temporary = `${target}.${process.pid}.tmp`;
  await fs.writeFile(temporary, `${JSON.stringify(toStore, null, 2)}\n`, { mode: 0o600 });
  await fs.rename(temporary, target);
}

export async function clearCredentials(): Promise<void> {
  const config = await loadConfig();
  delete config.apiKey;
  delete config.userId;
  await saveConfig(config);
}

export function isProjectTrusted(config: Config, root: string): boolean {
  return (config.trustedProjects ?? []).includes(path.resolve(root));
}

export async function trustProject(root: string): Promise<void> {
  const config = await loadConfig();
  const resolved = path.resolve(root);
  const trusted = new Set(config.trustedProjects ?? []);
  trusted.add(resolved);
  config.trustedProjects = [...trusted].sort();
  await saveConfig(config);
}
