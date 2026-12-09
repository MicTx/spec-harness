export type SpecState =
  | 'plan'
  | 'run'
  | 'deliver'
  | 'check-failed'
  | 'stalled'
  | 'parked-only'
  | 'push'
  | 'delivered'
  | 'elsewhere'
  | 'no-package'

export type SpecTaskStatus = 'checked' | 'ready' | 'blocked' | 'waiting'

export type SpecTaskRow = {
  id: string
  title: string
  checked: boolean
  status: SpecTaskStatus
  dependsOn: string[]
  boundary: string[]
  verify: string
  expect: string
  directive?: string
  conflictsWith?: string[]
}

export type SpecCriterion = {
  id: string
  text: string
  task: string
  passed: boolean
}

export type SpecDecisionOption = {
  id: string
  label: string
  [key: string]: unknown
}

export type SpecDecision = {
  id: string
  title?: string
  question?: string
  summary?: string
  options: SpecDecisionOption[]
  recommendation?: string
  [key: string]: unknown
}

export type SpecParkedItem = {
  id: string
  text: string
  [key: string]: unknown
}

export type SpecPackageSummary = {
  slug: string
  archived: boolean
  branch: string
  frozen: boolean
  tasks: { total: number; checked: number }
  criteria: { total: number; passed: number }
}

export type SpecStatusCard = {
  slug: string
  kind?: string
  repair_of?: string
  state: SpecState
  stage?: string
  goal?: string
  worktree?: string
  archived?: boolean
  task?: {
    id: string
    title: string
    boundary: string[]
    verify: string
    expect?: string
  } | null
  ready?: string[]
  parallel_wave?: string[]
  ready_tasks?: Array<{
    id: string
    title: string
    boundary: string[]
    verify: string
    expect?: string
    directive?: string
    conflicts_with?: string[]
  }>
  parked?: SpecParkedItem[]
  decisions?: SpecDecision[]
  criteria?: SpecCriterion[]
  failures?: string[]
  gate?: {
    passed: boolean
    errors: string[]
    findings?: unknown[]
    action?: { action?: string; subject?: string; detail?: string } | null
  }
  progress?: unknown[]
  reset_recommended?: boolean
  recovery?: {
    blocked?: string[]
    directive?: string
    pending?: string[]
    final_failed?: { id: string; verify: string } | boolean | null
    task?: string
  }
  next: string
  packages?: SpecPackageSummary[]
}

export type WorkspaceSummary = {
  id: string
  name: string
  path: string
  branch: string | null
  kind: 'worktree' | 'folder'
  hostId: string | null
}

export type SpecSnapshot =
  | { kind: 'no-workspace' }
  | { kind: 'remote-unsupported'; workspace: WorkspaceSummary; reason: string }
  | { kind: 'uninitialized'; workspace: WorkspaceSummary; specPyPath: string | null }
  | {
      kind: 'error'
      workspace: WorkspaceSummary
      specPyPath: string | null
      message: string
    }
  | {
      kind: 'ready'
      workspace: WorkspaceSummary
      specPyPath: string
      status: SpecStatusCard
      tasks: SpecTaskRow[]
      targetWorkspaceId: string | null
    }

export type DoctorHostCheck = {
  host: string
  installed?: boolean
  healthy: boolean
  issues?: string[]
  [key: string]: unknown
}

export type DoctorReport = {
  passed: boolean
  hosts: DoctorHostCheck[]
  non_v3_active: string[]
  legacy_git_hooks: string[]
  retired_git_hooks: string[]
  hygiene: {
    applicable: boolean
    clean: boolean
    [key: string]: unknown
  }
}

export type SpecActionKind = 'check-only' | 'check' | 'verify' | 'push' | 'doctor-fix'

export type ActionResult = {
  ok: boolean
  terminalId?: string
  command?: string
  error?: string
}

export {}

declare module 'orca' {
  interface PluginRequests {
    'spec.snapshot': { input?: { force?: boolean }; output: SpecSnapshot }
    'spec.doctor': { output: { ok: boolean; report?: DoctorReport; error?: string } }
    'spec.decide': {
      input: { decisionId: string; choice: string; reason: string }
      output: { ok: boolean; error?: string; snapshot?: SpecSnapshot }
    }
    'spec.runAction': {
      input: { action: SpecActionKind; taskId?: string }
      output: ActionResult
    }
    'spec.openWorkspace': {
      input: { workspaceId?: string; path?: string }
      output: { ok: boolean; error?: string }
    }
    'spec.openFile': {
      input: { relativePath: string }
      output: { ok: boolean; error?: string }
    }
  }
  interface PluginPanelEvents {
    'spec.updated': SpecSnapshot
  }
}
