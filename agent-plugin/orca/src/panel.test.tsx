import { assert, describe, mockHost, mount, test } from 'orca/testing'
import * as panelModule from './panel'
import type { DoctorReport, SpecSnapshot } from './protocol'

function makeSnapshot(overrides: Partial<Extract<SpecSnapshot, { kind: 'ready' }>> = {}): SpecSnapshot {
  return {
    kind: 'ready',
    workspace: {
      id: 'ws-local',
      name: 'demo-repo',
      path: '/workspace/demo-repo',
      branch: 'spec/2026-12-09_demo',
      kind: 'worktree',
      hostId: 'local'
    },
    specPyPath: '/workspace/demo-repo/scripts/spec.py',
    targetWorkspaceId: null,
    status: {
      slug: '2026-12-09_demo',
      kind: 'standard',
      state: 'run',
      stage: 'run',
      goal: 'goal: Build Orca MVP',
      task: {
        id: 'task-build',
        title: 'Build feature',
        boundary: ['src/app.ts'],
        verify: 'npm test'
      },
      ready: ['task-build'],
      parallel_wave: ['task-build'],
      criteria: [
        { id: 'C1', text: 'First done', task: 'task-init', passed: true },
        { id: 'C2', text: 'Feature built', task: 'task-build', passed: false }
      ],
      next: 'task-build: Build feature; verify: npm test'
    },
    tasks: [
      {
        id: 'task-init',
        title: 'Initialize',
        checked: true,
        status: 'checked',
        dependsOn: [],
        boundary: ['src/init.ts'],
        verify: 'npm test',
        expect: ''
      },
      {
        id: 'task-build',
        title: 'Build feature',
        checked: false,
        status: 'ready',
        dependsOn: ['task-init'],
        boundary: ['src/app.ts'],
        verify: 'npm test',
        expect: ''
      }
    ],
    ...overrides
  }
}

describe('Spec Harness Orca panel', () => {
  test('renders uninitialized and remote-unsupported states cleanly', async () => {
    const uninitHost = mockHost({
      requests: {
        'spec.snapshot': {
          kind: 'uninitialized',
          workspace: {
            id: 'ws-1',
            name: 'blank-repo',
            path: '/workspace/blank-repo',
            branch: 'main',
            kind: 'folder',
            hostId: 'local'
          },
          specPyPath: '/workspace/spec/scripts/spec.py'
        }
      }
    })
    const uninitPanel = await mount(panelModule, { host: uninitHost })
    assert.ok(uninitPanel.find({ text: /No \.spec\/specs tree/ }))
    assert.equal(uninitPanel.errors.length, 0)
    assert.equal(uninitPanel.refusals.length, 0)
    await uninitPanel.unmount()

    const remoteHost = mockHost({
      requests: {
        'spec.snapshot': {
          kind: 'remote-unsupported',
          workspace: {
            id: 'ws-ssh',
            name: 'remote-repo',
            path: '/srv/remote',
            branch: 'main',
            kind: 'worktree',
            hostId: 'ssh:box'
          },
          reason: 'Remote host is not supported locally.'
        }
      }
    })
    const remotePanel = await mount(panelModule, { host: remoteHost })
    assert.ok(remotePanel.find({ text: /Remote or WSL workspace/ }))
    assert.equal(remotePanel.errors.length, 0)
    assert.equal(remotePanel.refusals.length, 0)
    await remotePanel.unmount()
  })

  test('renders elsewhere state and focuses target worktree on button press', async () => {
    const opened: unknown[] = []
    const host = mockHost({
      requests: {
        'spec.snapshot': makeSnapshot({
          targetWorkspaceId: 'ws-target',
          status: {
            slug: '2026-12-09_demo',
            state: 'elsewhere',
            worktree: '/workspace/demo-repo/.spec/worktrees/2026-12-09_demo',
            next: 'Active package is in another worktree.'
          }
        }),
        'spec.openWorkspace': (input) => {
          opened.push(input)
          return { ok: true }
        }
      }
    })

    const panel = await mount(panelModule, { host })
    assert.ok(panel.find({ text: /Active package in another worktree/ }))
    await panel.press({ role: 'button', text: 'Open worktree' })
    assert.equal(opened.length, 1)
    assert.deepEqual(opened[0], {
      workspaceId: 'ws-target',
      path: '/workspace/demo-repo/.spec/worktrees/2026-12-09_demo'
    })
    assert.equal(panel.errors.length, 0)
    assert.equal(panel.refusals.length, 0)
    await panel.unmount()
  })

  test('renders run state, switches to tasks tab, and dispatches verify and preflight actions', async () => {
    const actions: unknown[] = []
    const host = mockHost({
      requests: {
        'spec.snapshot': makeSnapshot(),
        'spec.runAction': (input) => {
          actions.push(input)
          return { ok: true, terminalId: 'term-42', command: 'python3 ...' }
        }
      }
    })

    const panel = await mount(panelModule, { host })
    assert.ok(panel.find({ text: '2026-12-09_demo' }))
    assert.ok(panel.find({ text: /goal: Build Orca MVP/ }))

    await panel.press({ role: 'button', text: 'Verify task-build' })
    await panel.press({ role: 'button', text: 'Check (preflight)' })
    assert.deepEqual(actions, [
      { action: 'verify', taskId: 'task-build' },
      { action: 'check-only' }
    ])

    const tabs = panel.find({ role: 'tablist', label: 'Spec Harness views' })
    assert.ok(tabs)
    await panel.select(tabs, 'tasks')
    const table = panel.find({ label: 'Package tasks' })
    assert.ok(table)
    assert.deepEqual(panel.rowsOf(table), ['task-init', 'task-build'])
    assert.equal(panel.errors.length, 0)
    assert.equal(panel.refusals.length, 0)
    await panel.unmount()
  })

  test('enforces single-line reason on parked decisions and submits spec.decide', async () => {
    const decided: unknown[] = []
    const host = mockHost({
      requests: {
        'spec.snapshot': makeSnapshot({
          status: {
            slug: '2026-12-09_demo',
            state: 'parked-only',
            task: null,
            ready: [],
            decisions: [
              {
                id: 'P0',
                title: 'Select handoff option',
                options: [
                  { id: 'wait', label: 'Wait' },
                  { id: 'local-commit', label: 'Local commit' }
                ],
                recommendation: 'local-commit'
              }
            ],
            next: 'Parked P0 awaiting decision.'
          }
        }),
        'spec.decide': (input) => {
          decided.push(input)
          return { ok: true }
        }
      }
    })

    const panel = await mount(panelModule, { host })
    await panel.press({ role: 'button', text: 'Local commit' })
    assert.equal(decided.length, 0)
    assert.ok(panel.find({ text: /Enter a non-empty single-line reason/ }))

    const input = panel.find({ label: 'Reason for P0' })
    assert.ok(input)
    await panel.type(input, 'Keep local only')
    await panel.press({ role: 'button', text: 'Local commit' })
    assert.deepEqual(decided, [
      { decisionId: 'P0', choice: 'local-commit', reason: 'Keep local only' }
    ])
    assert.equal(panel.errors.length, 0)
    assert.equal(panel.refusals.length, 0)
    await panel.unmount()
  })

  test('loads doctor report when switching to Doctor tab', async () => {
    const report: DoctorReport = {
      passed: false,
      hosts: [{ host: 'claude', healthy: true }],
      non_v3_active: [],
      legacy_git_hooks: ['.git/hooks/pre-commit'],
      retired_git_hooks: [],
      hygiene: { applicable: true, clean: true }
    }
    const host = mockHost({
      requests: {
        'spec.snapshot': makeSnapshot(),
        'spec.doctor': { ok: true, report }
      }
    })

    const panel = await mount(panelModule, { host })
    const tabs = panel.find({ role: 'tablist', label: 'Spec Harness views' })
    assert.ok(tabs)
    await panel.select(tabs, 'doctor')
    assert.ok(panel.find({ text: /\.git\/hooks\/pre-commit/ }))
    const hostTable = panel.find({ label: 'Host hooks health' })
    assert.ok(hostTable)
    assert.deepEqual(panel.rowsOf(hostTable), ['claude'])
    assert.equal(panel.errors.length, 0)
    assert.equal(panel.refusals.length, 0)
    await panel.unmount()
  })
})
