// Owned by spec-harness.
const dispatcher = __SPEC_DISPATCHER__;
const executable = __SPEC_EXECUTABLE__;

export default async function specHook(input: { event: string; [key: string]: unknown }) {
  const { existsSync } = await import("node:fs");
  if (!existsSync(dispatcher)) return {};
  const { spawnSync } = await import("node:child_process");
  try {
    const result = spawnSync(executable, [dispatcher, "--host", "opencode", input.event], {
      input: JSON.stringify(input),
      encoding: "utf8",
    });
    if (result.error || (result.status !== 0 && result.status !== null)) return {};
    return result.stdout ? JSON.parse(result.stdout) : {};
  } catch {
    return {};
  }
}
