import { existsSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import type {
  ActionResult,
  SpecActionKind,
  SpecSnapshot,
  WorkspaceSummary
} from './protocol'
import {
  buildTerminalCommand,
  defaultExec,
  defaultPluginRoot,
  isLocalWorkspace,
  loadSnapshot,
  resolveDecision,
  resolveSpecPy,
  runDoctor,
  type RunnerEnv
} from './spec_runner'

export type WorkerDeps = {
  runnerEnv?: RunnerEnv
}

const NOTIFY_STATES = new Set(['parked-only', 'stalled', 'check-failed', 'delivered'])

function statusBarSpec(snapshot: SpecSnapshot): {
  id: 'spec-status'
  text: string
  tone: 'neutral' | 'accent' | 'success' | 'warning' | 'danger'
  tooltip: string
} {
  if (snapshot.kind === 'no-workspace') {
    return { id: 'spec-status', text: 'Spec: -', tone: 'neutral', tooltip: 'No focused workspace' }
  }
  if (snapshot.kind === 'remote-unsupported') {
    return { id: 'spec-status', text: 'Spec: Remote', tone: 'neutral', tooltip: snapshot.reason }
  }
  if (snapshot.kind === 'uninitialized') {
    return {
      id: 'spec-status',
      text: 'Spec: Init',
      tone: 'neutral',
      tooltip: `${snapshot.workspace.name}: no .spec/specs directory`
    }
  }
  if (snapshot.kind === 'error') {
    return { id: 'spec-status', text: 'Spec: Error', tone: 'danger', tooltip: snapshot.message }
  }

  const { state, slug, next } = snapshot.status
  let tone: 'neutral' | 'accent' | 'success' | 'warning' | 'danger' = 'accent'
  if (state === 'delivered') {
    tone = 'success'
  } else if (state === 'parked-only' || state === 'elsewhere' || state === 'push') {
    tone = 'warning'
  } else if (state === 'stalled' || state === 'check-failed') {
    tone = 'danger'
  } else if (state === 'no-package') {
    tone = 'neutral'
  }
  return {
    id: 'spec-status',
    text: `Spec: ${state}`,
    tone,
    tooltip: `${slug}: ${next}`
  }
}

function actionTitle(action: SpecActionKind, taskId?: string): string {
  if (action === 'verify') {
    return `Spec Verify: ${taskId ?? ''}`
  }
  if (action === 'check-only') {
    return 'Spec Check (Preflight)'
  }
  if (action === 'check') {
    return 'Spec Check & Deliver'
  }
  if (action === 'push') {
    return 'Spec Push'
  }
  return 'Spec Doctor Fix'
}

export function createWorker(deps: WorkerDeps = {}) {
  return function activate(orca: OrcaWorkerApi): void {
    const workspaces = new Map<string, WorkspaceSummary>()
    let activeWorkspaceId: string | null = null
    let lastNotifiedKey: string | null = null
    let latestSnapshot: SpecSnapshot = { kind: 'no-workspace' }
    let refreshSeq = 0

    async function syncWorkspaceList(): Promise<void> {
      try {
        const res = await orca.host.call('workspace.list', { includeStatus: false })
        workspaces.clear()
        for (const ws of res.workspaces) {
          workspaces.set(ws.id, {
            id: ws.id,
            name: ws.name,
            path: ws.path,
            branch: ws.branch,
            kind: ws.kind,
            hostId: ws.hostId
          })
        }
      } catch (err: unknown) {
        orca.log(`workspace.list failed: ${err instanceof Error ? err.message : String(err)}`)
      }
    }

    async function resolveActiveWorkspace(): Promise<WorkspaceSummary | null> {
      if (!activeWorkspaceId) {
        try {
          const ctx = await orca.host.call('workspace.readContext')
          activeWorkspaceId = ctx?.workspaceId ?? null
        } catch {
          activeWorkspaceId = null
        }
      }
      if (!activeWorkspaceId) {
        if (workspaces.size === 0) {
          await syncWorkspaceList()
        }
        return null
      }
      let ws = workspaces.get(activeWorkspaceId) ?? null
      if (!ws) {
        await syncWorkspaceList()
        ws = workspaces.get(activeWorkspaceId) ?? null
      }
      return ws
    }

    async function buildRunnerEnv(): Promise<RunnerEnv> {
      const base = deps.runnerEnv ?? {}
      let pythonBin = base.pythonBin ?? ''
      let specRuntimeDir = base.specRuntimeDir ?? ''
      try {
        const settings = await orca.settings.get()
        if (!pythonBin && typeof settings.pythonBin === 'string') {
          pythonBin = settings.pythonBin
        }
        if (!specRuntimeDir && typeof settings.specRuntimeDir === 'string') {
          specRuntimeDir = settings.specRuntimeDir
        }
      } catch {
        // Ignore settings read failure and fall back to defaults.
      }
      return {
        exec: base.exec ?? defaultExec,
        fileExists: base.fileExists ?? existsSync,
        readText: base.readText,
        pluginRoot: base.pluginRoot ?? defaultPluginRoot(),
        homeDir: base.homeDir ?? os.homedir(),
        pythonBin,
        specRuntimeDir
      }
    }

    async function updateStatusBarSafe(snapshot: SpecSnapshot): Promise<void> {
      if (!orca.host.has('statusBar.update')) {
        return
      }
      try {
        await orca.host.call('statusBar.update', statusBarSpec(snapshot))
      } catch {
        // Ignore status bar refusal in headless/non-desktop test environments.
      }
    }

    async function maybeNotify(snapshot: SpecSnapshot): Promise<void> {
      if (snapshot.kind !== 'ready') {
        return
      }
      const { state, slug, next } = snapshot.status
      if (!NOTIFY_STATES.has(state)) {
        return
      }
      const key = `${snapshot.workspace.id}:${slug}:${state}`
      if (key === lastNotifiedKey) {
        return
      }
      lastNotifiedKey = key
      try {
        await orca.host.call('notifications.show', {
          title: `Spec ${slug}: ${state}`,
          body: next
        })
      } catch {
        // Notification delivery is best-effort.
      }
    }

    async function refreshSnapshot(): Promise<SpecSnapshot> {
      const seq = ++refreshSeq
      const ws = await resolveActiveWorkspace()
      const env = await buildRunnerEnv()
      const snapshot: SpecSnapshot = ws
        ? await loadSnapshot(ws, Array.from(workspaces.values()), env)
        : { kind: 'no-workspace' }

      if (seq !== refreshSeq) {
        return latestSnapshot
      }

      latestSnapshot = snapshot
      orca.panels.post('spec.updated', snapshot)
      await updateStatusBarSafe(snapshot)
      await maybeNotify(snapshot)
      return snapshot
    }

    orca.events.on('workspace.created', (payload) => {
      const id = payload.workspaceListId ?? payload.workspaceId
      workspaces.set(id, {
        id,
        name: path.basename(payload.path) || payload.branch,
        path: payload.path,
        branch: payload.branch,
        kind: payload.kind,
        hostId: 'local'
      })
    })

    orca.events.on('workspace.removed', (payload) => {
      const id = payload.workspaceListId ?? payload.workspaceId
      workspaces.delete(id)
      if (activeWorkspaceId === id) {
        activeWorkspaceId = null
        void refreshSnapshot()
      }
    })

    orca.events.on('workspace.changed', (payload) => {
      activeWorkspaceId = payload.context?.workspaceId ?? null
      void refreshSnapshot()
    })

    orca.events.on('agent.status.changed', () => {
      void refreshSnapshot()
    })

    orca.panels.handle('spec.snapshot', async () => {
      return await refreshSnapshot()
    })

    orca.panels.handle('spec.doctor', async () => {
      const ws = await resolveActiveWorkspace()
      if (!ws) {
        return { ok: false, error: 'No focused workspace.' }
      }
      const env = await buildRunnerEnv()
      return await runDoctor(ws, env)
    })

    orca.panels.handle('spec.decide', async (input) => {
      const ws = await resolveActiveWorkspace()
      if (!ws) {
        return { ok: false, error: 'No focused workspace.' }
      }
      const env = await buildRunnerEnv()
      const res = await resolveDecision(ws, input, env)
      if (!res.ok) {
        return res
      }
      const snapshot = await refreshSnapshot()
      return { ok: true, snapshot }
    })

    orca.panels.handle('spec.runAction', async (input): Promise<ActionResult> => {
      const ws = await resolveActiveWorkspace()
      if (!ws) {
        return { ok: false, error: 'No focused workspace.' }
      }
      if (!isLocalWorkspace(ws)) {
        return { ok: false, error: 'Cannot launch local spec.py on a remote/WSL workspace.' }
      }
      const env = await buildRunnerEnv()
      const specPyPath = resolveSpecPy(
        ws.path,
        env.specRuntimeDir ?? '',
        env.pluginRoot ?? defaultPluginRoot(),
        env.homeDir ?? os.homedir(),
        env.fileExists
      )
      if (!specPyPath) {
        return { ok: false, error: 'Could not locate scripts/spec.py.' }
      }
      const pythonBin = env.pythonBin?.trim() || 'python3'
      let command: string
      try {
        command = buildTerminalCommand(pythonBin, specPyPath, ws.path, input.action, input.taskId)
      } catch (err: unknown) {
        return { ok: false, error: err instanceof Error ? err.message : String(err) }
      }
      try {
        const term = await orca.host.call('terminal.create', {
          workspaceId: ws.id,
          title: actionTitle(input.action, input.taskId),
          command
        })
        return { ok: true, terminalId: term.terminalId, command }
      } catch (err: unknown) {
        return { ok: false, error: err instanceof Error ? err.message : String(err) }
      }
    })

    orca.panels.handle('spec.openWorkspace', async (input) => {
      let targetId = input.workspaceId
      if (!targetId && input.path) {
        await syncWorkspaceList()
        const normalized = path.resolve(input.path).replace(/[\\/]+$/, '')
        const match = Array.from(workspaces.values()).find(
          (w) => path.resolve(w.path).replace(/[\\/]+$/, '') === normalized
        )
        targetId = match?.id
      }
      if (!targetId) {
        return { ok: false, error: 'Target workspace is not registered in Orca.' }
      }
      try {
        await orca.host.call('workspace.open', { workspaceId: targetId })
        return { ok: true }
      } catch (err: unknown) {
        return { ok: false, error: err instanceof Error ? err.message : String(err) }
      }
    })

    orca.panels.handle('spec.openFile', async (input) => {
      const ws = await resolveActiveWorkspace()
      if (!ws) {
        return { ok: false, error: 'No focused workspace.' }
      }
      const cleaned = input.relativePath.replace(/^[/\\]+/, '')
      const target = path.resolve(ws.path, cleaned)
      const rootResolved = path.resolve(ws.path)
      if (target !== rootResolved && !target.startsWith(rootResolved + path.sep)) {
        return { ok: false, error: 'Refused to open file outside workspace.' }
      }
      try {
        await orca.host.call('editor.open', { workspaceId: ws.id, path: target })
        return { ok: true }
      } catch (err: unknown) {
        return { ok: false, error: err instanceof Error ? err.message : String(err) }
      }
    })
  }
}

export default createWorker()
