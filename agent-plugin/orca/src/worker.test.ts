import path from 'node:path'
import { assert, describe, mockHost, mountWorker, test } from 'orca/testing'
import { mergeTaskRows, parseTasksMarkdown } from './tasks_parser'
import { buildTerminalCommand, isLocalWorkspace, resolveSpecPy, type CommandOutcome } from './spec_runner'
import { createWorker } from './worker'

const SAMPLE_TASKS_MD = `- [x] Guard external linked worktrees in push.py
  - id: push-external-worktree-guard
  - boundary: scripts/push.py, tests/test_git_hooks.py
  - verify: \`pytest tests/test_git_hooks.py\`
  - origin: planned

- [ ] Implement worker core
  - id: orca-plugin-worker-core
  - depends-on: push-external-worktree-guard
  - boundary: new:agent-plugin/orca/src/worker.ts
  - verify: \`orca plugin test agent-plugin/orca\`
  - expect: green
  - origin: planned

- [ ] Implement panel UI
  - id: orca-plugin-panel-and-docs
  - depends-on: orca-plugin-worker-core
  - boundary: new:agent-plugin/orca/src/panel.tsx
  - verify: \`orca plugin check agent-plugin/orca\`
  - origin: planned
`

const SAMPLE_STATUS = {
  slug: '2026-12-09_demo',
  kind: 'standard',
  state: 'run',
  stage: 'run',
  goal: 'goal: Deliver Orca MVP',
  task: {
    id: 'orca-plugin-worker-core',
    title: 'Implement worker core',
    boundary: ['new:agent-plugin/orca/src/worker.ts'],
    verify: 'orca plugin test agent-plugin/orca',
    expect: 'green'
  },
  ready: ['orca-plugin-worker-core'],
  parallel_wave: ['orca-plugin-worker-core'],
  ready_tasks: [
    {
      id: 'orca-plugin-worker-core',
      title: 'Implement worker core',
      boundary: ['new:agent-plugin/orca/src/worker.ts'],
      verify: 'orca plugin test agent-plugin/orca',
      directive: 'Re-run unit tests'
    }
  ],
  parked: [],
  decisions: [],
  criteria: [{ id: 'C1', text: 'Worker passes', task: 'orca-plugin-worker-core', passed: false }],
  failures: [],
  gate: { passed: true, errors: [], findings: [], action: null },
  progress: [1, 3, 'abc'],
  reset_recommended: false,
  recovery: { blocked: [], pending: [] },
  next: 'orca-plugin-worker-core: Implement worker core; verify: orca plugin test agent-plugin/orca'
}

function makeWorkspaceHost(overrides?: Record<string, unknown>) {
  return mockHost({
    results: {
      'workspace.readContext': {
        workspaceId: 'ws-local',
        branch: 'spec/2026-12-09_demo',
        displayName: 'demo-repo',
        terminals: []
      },
      'workspace.list': {
        workspaces: [
          {
            id: 'ws-local',
            kind: 'worktree',
            name: 'demo-repo',
            path: '/workspace/demo-repo',
            branch: 'spec/2026-12-09_demo',
            hostId: 'local'
          },
          {
            id: 'ws-remote',
            kind: 'worktree',
            name: 'remote-repo',
            path: '/srv/remote-repo',
            branch: 'main',
            hostId: 'ssh:devbox'
          }
        ],
        truncated: false
      },
      'statusBar.update': { ok: true },
      'notifications.show': { delivered: true },
      'terminal.create': { terminalId: 'term-1' },
      'workspace.open': { opened: true },
      'editor.open': { opened: true },
      ...overrides
    }
  })
}

describe('tasks_parser & spec_runner helpers', () => {
  test('parses tasks.md and merges checked/ready/blocked/waiting states', () => {
    const parsed = parseTasksMarkdown(SAMPLE_TASKS_MD)
    assert.equal(parsed.length, 3)
    const rows = mergeTaskRows(parsed, {
      ready: ['orca-plugin-worker-core'],
      ready_tasks: SAMPLE_STATUS.ready_tasks,
      recovery: { blocked: [] }
    })
    assert.deepEqual(
      rows.map((r) => [r.id, r.status]),
      [
        ['push-external-worktree-guard', 'checked'],
        ['orca-plugin-worker-core', 'ready'],
        ['orca-plugin-panel-and-docs', 'waiting']
      ]
    )
    assert.equal(rows[1].directive, 'Re-run unit tests')
  })

  test('resolves spec.py precedence without relying on cwd', () => {
    const existing = new Set([
      '/custom/runtime/scripts/spec.py',
      '/plugin/skills/spec/scripts/spec.py',
      '/sandbox/dev/.agents/skills/spec/scripts/spec.py'
    ])
    const check = (p: string) => existing.has(p)

    assert.equal(
      resolveSpecPy('/workspace/app', '/custom/runtime', '/plugin', '/sandbox/dev', check),
      '/custom/runtime/scripts/spec.py'
    )
    assert.equal(
      resolveSpecPy('/workspace/app', '', '/plugin', '/sandbox/dev', check),
      '/plugin/skills/spec/scripts/spec.py'
    )
  })

  test('rejects WSL workspace paths in all documented forms', () => {
    const paths = [
      String.raw`\\wsl.localhost\Ubuntu\home\user`,
      String.raw`\\wsl$\Ubuntu\home\user`,
      'wsl://Ubuntu/home/user',
      '//wsl.localhost/Ubuntu/home/user',
      '//WSL.LOCALHOST/Ubuntu/home/user'
    ]

    for (const path of paths) {
      assert.equal(isLocalWorkspace({ hostId: 'local', path }), false, path)
    }
    assert.equal(isLocalWorkspace({ hostId: 'local', path: '/workspace/repo' }), true)
  })

  test('builds shell-quoted terminal commands safely', () => {
    const cmd = buildTerminalCommand(
      '/usr/bin/python3',
      '/plugin/skills/spec/scripts/spec.py',
      "/tmp/it's-repo",
      'verify',
      'orca-plugin-worker-core'
    )
    assert.equal(
      cmd,
      "'/usr/bin/python3' '/plugin/skills/spec/scripts/spec.py' --root '/tmp/it'\\''s-repo' verify 'orca-plugin-worker-core'"
    )
  })
})

describe('Spec Harness Orca worker', () => {
  test('returns uninitialized without invoking spec.py when .spec/specs is missing', async () => {
    let execCalled = false
    const host = makeWorkspaceHost()
    const worker = await mountWorker(
      {
        default: createWorker({
          runnerEnv: {
            pluginRoot: '/plugin',
            homeDir: '/sandbox/dev',
            fileExists: (p) => p === '/plugin/skills/spec/scripts/spec.py',
            exec: async () => {
              execCalled = true
              return { exitCode: 0, stdout: '{}', stderr: '' }
            }
          }
        })
      },
      { host }
    )

    const snap = await worker.request('spec.snapshot')
    assert.equal(snap.kind, 'uninitialized')
    assert.equal(execCalled, false)
    assert.equal(worker.refusals.length, 0)
  })

  test('returns remote-unsupported on ssh workspace', async () => {
    const host = makeWorkspaceHost({
      'workspace.readContext': {
        workspaceId: 'ws-remote',
        branch: 'main',
        displayName: 'remote-repo',
        terminals: []
      }
    })
    const worker = await mountWorker(
      {
        default: createWorker({
          runnerEnv: {
            fileExists: () => true,
            exec: async () => ({ exitCode: 0, stdout: '{}', stderr: '' })
          }
        })
      },
      { host }
    )

    const snap = await worker.request('spec.snapshot')
    assert.equal(snap.kind, 'remote-unsupported')
    assert.equal(worker.refusals.length, 0)
  })

  test('loads active snapshot once, merges tasks, updates statusBar, and dispatches actions via terminal.create', async () => {
    const calls: string[][] = []
    const host = makeWorkspaceHost()
    const worker = await mountWorker(
      {
        default: createWorker({
          runnerEnv: {
            pluginRoot: '/plugin',
            homeDir: '/sandbox/dev',
            fileExists: (p) =>
              p === '/workspace/demo-repo/.spec/specs' ||
              p === '/workspace/demo-repo/.spec/specs/2026-12-09_demo/tasks.md' ||
              p === '/plugin/skills/spec/scripts/spec.py',
            readText: async () => SAMPLE_TASKS_MD,
            exec: async (_bin, args): Promise<CommandOutcome> => {
              calls.push(args)
              return { exitCode: 0, stdout: JSON.stringify(SAMPLE_STATUS), stderr: '' }
            }
          }
        })
      },
      { host }
    )

    const snap = await worker.request('spec.snapshot')
    assert.equal(snap.kind, 'ready')
    if (snap.kind !== 'ready') {
      assert.fail('expected ready snapshot')
    }
    assert.equal(snap.tasks.length, 3)
    // mountWorker delivers initial workspace.changed before explicit spec.snapshot; each refresh runs status --json once (never next --json).
    assert.ok(calls.length >= 1)
    for (const call of calls) {
      assert.equal(call[3], 'status')
      assert.equal(call[4], '--json')
    }
    calls.length = 0
    await worker.request('spec.snapshot')
    assert.equal(calls.length, 1)
    assert.ok(host.callsOf('statusBar.update').length >= 1)

    const action = await worker.request('spec.runAction', {
      action: 'verify',
      taskId: 'orca-plugin-worker-core'
    })
    assert.equal(action.ok, true)
    assert.equal(action.terminalId, 'term-1')
    assert.equal(host.callsOf('terminal.create').length, 1)
    assert.equal(host.callsOf('terminal.sendText').length, 0)
    assert.equal(worker.refusals.length, 0)
  })

  test('validates parked decision reason and submits spec.py decide', async () => {
    const calls: string[][] = []
    const host = makeWorkspaceHost()
    const worker = await mountWorker(
      {
        default: createWorker({
          runnerEnv: {
            pluginRoot: '/plugin',
            homeDir: '/sandbox/dev',
            fileExists: (p) =>
              p === '/workspace/demo-repo/.spec/specs' ||
              p === '/plugin/skills/spec/scripts/spec.py',
            exec: async (_bin, args): Promise<CommandOutcome> => {
              calls.push(args)
              if (args.includes('decide')) {
                return { exitCode: 0, stdout: '{}', stderr: '' }
              }
              return { exitCode: 0, stdout: JSON.stringify(SAMPLE_STATUS), stderr: '' }
            }
          }
        })
      },
      { host }
    )

    const bad = await worker.request('spec.decide', {
      decisionId: 'P1',
      choice: 'resolve',
      reason: 'line1\nline2'
    })
    assert.equal(bad.ok, false)

    const good = await worker.request('spec.decide', {
      decisionId: 'P1',
      choice: 'resolve',
      reason: 'Approved in panel'
    })
    assert.equal(good.ok, true)
    const decideCall = calls.find((c) => c.includes('decide'))
    assert.ok(decideCall)
    assert.deepEqual(decideCall?.slice(3), [
      'decide',
      '--resolve',
      'P1',
      '--choice',
      'resolve',
      '--by',
      'user orca-panel',
      'Approved in panel'
    ])
    assert.equal(worker.refusals.length, 0)
  })

  test('parses spec.doctor JSON even when exit code is 1 and deduplicates state notifications', async () => {
    const parkedStatus = { ...SAMPLE_STATUS, state: 'parked-only', ready: [], task: null }
    const host = makeWorkspaceHost()
    const worker = await mountWorker(
      {
        default: createWorker({
          runnerEnv: {
            pluginRoot: '/plugin',
            homeDir: '/sandbox/dev',
            fileExists: (p) =>
              p === '/workspace/demo-repo/.spec/specs' ||
              p === '/plugin/skills/spec/scripts/spec.py',
            exec: async (_bin, args): Promise<CommandOutcome> => {
              if (args.includes('doctor')) {
                return {
                  exitCode: 1,
                  stdout: JSON.stringify({
                    passed: false,
                    hosts: [{ host: 'claude', healthy: true }],
                    non_v3_active: [],
                    legacy_git_hooks: ['.git/hooks/pre-push'],
                    retired_git_hooks: [],
                    hygiene: { applicable: true, clean: true }
                  }),
                  stderr: ''
                }
              }
              return { exitCode: 0, stdout: JSON.stringify(parkedStatus), stderr: '' }
            }
          }
        })
      },
      { host }
    )

    const doc = await worker.request('spec.doctor')
    assert.equal(doc.ok, true)
    assert.equal(doc.report?.passed, false)
    assert.deepEqual(doc.report?.legacy_git_hooks, ['.git/hooks/pre-push'])

    await worker.emit('agent.status.changed', {
      workspaceId: 'ws-local',
      paneKey: 'pane-1',
      state: 'done',
      receivedAt: 1000
    })
    await worker.emit('agent.status.changed', {
      workspaceId: 'ws-local',
      paneKey: 'pane-1',
      state: 'done',
      receivedAt: 2000
    })

    // Give async fire-and-forget event handlers a microtask tick to settle.
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(host.callsOf('notifications.show').length, 1)
    assert.equal(host.callsOf('terminal.sendText').length, 0)
    assert.equal(worker.refusals.length, 0)
    assert.ok(path.isAbsolute('/plugin'))
  })
})
