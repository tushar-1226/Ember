/**
 * `ember login` and `ember logout`.
 *
 * Plain stdout rather than Ink: this is a short linear exchange, and printing a
 * URL people need to copy out of their scrollback is something a full-screen
 * renderer actively gets in the way of.
 */

import { spawn } from "node:child_process";

import {
  clearCredentials,
  defaultLabel,
  loadConfig,
  saveConfig,
  startDeviceLogin,
  waitForApproval,
  LoginError,
} from "@ember-ai/core";

/** Best-effort: the printed URL is the real interface, this is a convenience. */
function openBrowser(url: string): void {
  const opener =
    process.platform === "darwin" ? "open" : process.platform === "win32" ? "start" : "xdg-open";
  try {
    const child = spawn(opener, [url], { stdio: "ignore", detached: true, shell: process.platform === "win32" });
    child.on("error", () => {});
    child.unref();
  } catch {
    // No browser here — the user has the URL either way.
  }
}

export async function login(): Promise<number> {
  const config = await loadConfig();

  try {
    const request = await startDeviceLogin(config.apiUrl, defaultLabel());

    console.log("");
    console.log(`  Confirm this device at  ${request.verification_url_complete}`);
    console.log(`  Your code is            ${request.user_code}`);
    console.log("");
    console.log("  Waiting…  (ctrl-c to cancel)");

    openBrowser(request.verification_url_complete);

    const { apiKey, userId } = await waitForApproval(config.apiUrl, request);
    await saveConfig({ ...config, apiKey, userId });

    console.log("");
    console.log("  Connected. Run `ember` in a project to start.");
    console.log("");
    return 0;
  } catch (e) {
    console.error("");
    console.error(`  ${e instanceof LoginError ? e.message : (e as Error).message}`);
    console.error("");
    return 1;
  }
}

export async function logout(): Promise<number> {
  await clearCredentials();
  console.log("");
  console.log("  Signed out on this machine.");
  console.log("  The key is still listed under Settings on the web until you revoke it there.");
  console.log("");
  return 0;
}
