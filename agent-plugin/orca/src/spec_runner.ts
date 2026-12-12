import { execFile } from 'node:child_process'
import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import type {
  DoctorReport,
  SpecActionKind,
  SpecSnapshot,
  SpecStatusCard,
  WorkspaceSummary
} from './protocol'
import { mergeTaskRows, parseTasksMarkdown } from './tasks_parser'

const execFileAsync = promisify(execFile)

export type CommandOutcome = {
  exitCode: number
  stdout: string
  stderr: string
}

export type RunnerEnv = {
  exec?: (bin: string, args: string[], cwd?: string) => Promise<CommandOutcome>
  fileExists?: (targetPath: string) => boolean
  readText?: (targetPath: string) => Promise<string>
  pluginRoot?: string
  homeDir?: string
  pythonBin?: string
  specRuntimeDir?: string
}

export function defaultPluginRoot(): string {
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
}

export async function defaultExec(bin: string, args: string[], cwd?: string): Promise<CommandOutcome> {
  try {
    const res = await execFileAsync(bin, args, {
      cwd,
      timeout: 15000,
      maxBuffer: 4 * 1024 * 1024
    })
    return { exitCode: 0, stdout: res.stdout, stderr: res.stderr }
  } catch (err: unknown) {
    const e = err as { code?: number | string; stdout?: string; stderr?: string; message?: string }
    const exitCode = typeof e.code === 'number' ? e.code : 1
    return {
      exitCode,
      stdout: e.stdout ?? '',
      stderr: e.stderr || e.message || String(err)
    }
  }
}

export function isLocalWorkspace(ws: Pick<WorkspaceSummary, 'hostId' | 'path'>): boolean {
  if (ws.hostId !== null && ws.hostId !== 'local') {
    return false
  }
  const p = ws.path.trim()
  if (/^\\\\wsl/i.test(p) || /^wsl:/i.test(p) || /^\/\/wsl\.localhost\//i.test(p)) {
    return false
  }
  return true
}

export function resolveSpecPy(
  workspacePath: string,
  configuredDir: string,
  pluginRoot: string,
  homeDir: string,
  fileExists: (targetPath: string) => boolean = existsSync
): string | null {
  const candidates: string[] = []
  const trimmedConfig = configuredDir.trim()
  if (trimmedConfig) {
    if (trimmedConfig.endsWith('.py')) {
      candidates.push(trimmedConfig)
    } else {
      candidates.push(path.join(trimmedConfig, 'scripts', 'spec.py'))
      candidates.push(path.join(trimmedConfig, 'spec.py'))
    }
  }

  candidates.push(path.join(workspacePath, 'scripts', 'spec.py'))
  candidates.push(path.join(pluginRoot, 'skills', 'spec', 'scripts', 'spec.py'))
  candidates.push(path.join(homeDir, '.agents', 'skills', 'spec', 'scripts', 'spec.py'))
  candidates.push(path.join(homeDir, '.claude', 'skills', 'spec', 'scripts', 'spec.py'))
  candidates.push(path.join(homeDir, '.codex', 'skills', 'spec', 'scripts', 'spec.py'))

  for (const candidate of candidates) {
    if (fileExists(candidate)) {
      return candidate
    }
  }
  return null
}

function normalizePath(p: string): string {
  return path.resolve(p).replace(/[\\/]+$/, '')
}

function findMatchingWorkspaceId(
  worktreePath: string | undefined,
  workspaces: readonly WorkspaceSummary[]
): string | null {
  if (!worktreePath) {
    return null
  }
  const wanted = normalizePath(worktreePath)
  const hit = workspaces.find((ws) => normalizePath(ws.path) === wanted)
  return hit ? hit.id : null
}

const NON_ACTIVE_STATES = new Set(['no-package', 'elsewhere', 'delivered', 'push'])

export async function loadSnapshot(
  ws: WorkspaceSummary,
  knownWorkspaces: readonly WorkspaceSummary[],
  env: RunnerEnv = {}
): Promise<SpecSnapshot> {
  if (!isLocalWorkspace(ws)) {
    return {
      kind: 'remote-unsupported',
      workspace: ws,
      reason: `Workspace host "${ws.hostId ?? 'remote'}" is remote/WSL; run spec.py from its terminal directly.`
    }
  }

  const fileExists = env.fileExists ?? existsSync
  const readText = env.readText ?? ((targetPath: string) => readFile(targetPath, 'utf8'))
  const exec = env.exec ?? defaultExec
  const pluginRoot = env.pluginRoot ?? defaultPluginRoot()
  const homeDir = env.homeDir ?? os.homedir()
  const pythonBin = env.pythonBin?.trim() || 'python3'

  const specPyPath = resolveSpecPy(
    ws.path,
    env.specRuntimeDir ?? '',
    pluginRoot,
    homeDir,
    fileExists
  )

  const specsDir = path.join(ws.path, '.spec', 'specs')
  if (!fileExists(specsDir)) {
    return {
      kind: 'uninitialized',
      workspace: ws,
      specPyPath
    }
  }

  if (!specPyPath) {
    return {
      kind: 'error',
      workspace: ws,
      specPyPath: null,
      message: 'Could not locate Spec Harness runtime (scripts/spec.py). Set specRuntimeDir in plugin settings.'
    }
  }

  const res = await exec(pythonBin, [specPyPath, '--root', ws.path, 'status', '--json'], ws.path)
  if (res.exitCode !== 0) {
    return {
      kind: 'error',
      workspace: ws,
      specPyPath,
      message: (res.stderr || res.stdout || `spec.py status exited with ${res.exitCode}`).trim()
    }
  }

  let status: SpecStatusCard
  try {
    status = JSON.parse(res.stdout) as SpecStatusCard
  } catch (err: unknown) {
    return {
      kind: 'error',
      workspace: ws,
      specPyPath,
      message: `Invalid JSON from spec.py status: ${err instanceof Error ? err.message : String(err)}`
    }
  }

  let tasks = [] as ReturnType<typeof mergeTaskRows>
  if (status.slug && !NON_ACTIVE_STATES.has(status.state)) {
    const tasksPath = path.join(specsDir, status.slug, 'tasks.md')
    if (fileExists(tasksPath)) {
      try {
        const md = await readText(tasksPath)
        tasks = mergeTaskRows(parseTasksMarkdown(md), status)
      } catch {
        tasks = []
      }
    }
  }

  const targetWorkspaceId =
    status.state === 'elsewhere'
      ? findMatchingWorkspaceId(status.worktree, knownWorkspaces)
      : null

  return {
    kind: 'ready',
    workspace: ws,
    specPyPath,
    status,
    tasks,
    targetWorkspaceId
  }
}

export async function runDoctor(
  ws: WorkspaceSummary,
  env: RunnerEnv = {}
): Promise<{ ok: boolean; report?: DoctorReport; error?: string }> {
  if (!isLocalWorkspace(ws)) {
    return { ok: false, error: 'Doctor checks are only supported on local workspaces.' }
  }
  const fileExists = env.fileExists ?? existsSync
  const exec = env.exec ?? defaultExec
  const specPyPath = resolveSpecPy(
    ws.path,
    env.specRuntimeDir ?? '',
    env.pluginRoot ?? defaultPluginRoot(),
    env.homeDir ?? os.homedir(),
    fileExists
  )
  if (!specPyPath) {
    return { ok: false, error: 'Could not locate scripts/spec.py.' }
  }
  const pythonBin = env.pythonBin?.trim() || 'python3'
  const res = await exec(pythonBin, [specPyPath, '--root', ws.path, 'doctor'], ws.path)
  if (!res.stdout.trim()) {
    return {
      ok: false,
      error: (res.stderr || `spec.py doctor exited with ${res.exitCode}`).trim()
    }
  }
  try {
    const report = JSON.parse(res.stdout) as DoctorReport
    return { ok: true, report }
  } catch (err: unknown) {
    return {
      ok: false,
      error: `Invalid JSON from spec.py doctor: ${err instanceof Error ? err.message : String(err)}`
    }
  }
}

export async function resolveDecision(
  ws: WorkspaceSummary,
  input: { decisionId: string; choice: string; reason: string },
  env: RunnerEnv = {}
): Promise<{ ok: boolean; error?: string }> {
  if (!isLocalWorkspace(ws)) {
    return { ok: false, error: 'Cannot submit parked decisions on a remote/WSL workspace.' }
  }
  const decisionId = input.decisionId.trim()
  const choice = input.choice.trim()
  const reason = input.reason.trim()

  if (!/^P\d+$/.test(decisionId)) {
    return { ok: false, error: `Invalid parked decision id: "${decisionId}".` }
  }
  if (!choice) {
    return { ok: false, error: 'Decision choice is required.' }
  }
  if (!reason || /[\r\n]/.test(reason)) {
    return { ok: false, error: 'A non-empty single-line reason is required.' }
  }

  const fileExists = env.fileExists ?? existsSync
  const exec = env.exec ?? defaultExec
  const specPyPath = resolveSpecPy(
    ws.path,
    env.specRuntimeDir ?? '',
    env.pluginRoot ?? defaultPluginRoot(),
    env.homeDir ?? os.homedir(),
    fileExists
  )
  if (!specPyPath) {
    return { ok: false, error: 'Could not locate scripts/spec.py.' }
  }
  const pythonBin = env.pythonBin?.trim() || 'python3'
  const res = await exec(
    pythonBin,
    [
      specPyPath,
      '--root',
      ws.path,
      'decide',
      '--resolve',
      decisionId,
      '--choice',
      choice,
      '--by',
      'user orca-panel',
      reason
    ],
    ws.path
  )
  if (res.exitCode !== 0) {
    return {
      ok: false,
      error: (res.stderr || res.stdout || `spec.py decide exited with ${res.exitCode}`).trim()
    }
  }
  return { ok: true }
}

export function shellQuote(arg: string): string {
  return `'${arg.replace(/'/g, `'\\''`)}'`
}

export function buildTerminalCommand(
  pythonBin: string,
  specPyPath: string,
  workspacePath: string,
  action: SpecActionKind,
  taskId?: string
): string {
  const base = [shellQuote(pythonBin), shellQuote(specPyPath), '--root', shellQuote(workspacePath)]
  if (action === 'check-only') {
    return [...base, 'check', '--check-only'].join(' ')
  }
  if (action === 'check') {
    return [...base, 'check'].join(' ')
  }
  if (action === 'push') {
    return [...base, 'push'].join(' ')
  }
  if (action === 'doctor-fix') {
    return [...base, 'doctor', '--fix'].join(' ')
  }
  if (action === 'verify') {
    const cleanTask = (taskId ?? '').trim()
    if (!/^[A-Za-z0-9._-]+$/.test(cleanTask)) {
      throw new Error(`Invalid task id for verify: "${cleanTask}"`)
    }
    return [...base, 'verify', shellQuote(cleanTask)].join(' ')
  }
  throw new Error(`Unsupported Spec action: ${String(action)}`)
}
