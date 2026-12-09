import { defineCheck } from 'orca/testing'
import type { SpecSnapshot } from './protocol'

const RUN_SNAPSHOT: SpecSnapshot = {
  kind: 'ready',
  workspace: {
    id: 'ws-run',
    name: 'spec',
    path: '/workspace/spec',
    branch: 'spec/2026-12-09_demo',
    kind: 'worktree',
    hostId: 'local'
  },
  specPyPath: '/workspace/spec/scripts/spec.py',
  targetWorkspaceId: null,
  status: {
    slug: '2026-12-09_demo',
    kind: 'standard',
    state: 'run',
    stage: 'run',
    goal: 'goal: Deliver Orca control-plane MVP',
    task: {
      id: 'orca-plugin-panel-and-docs',
      title: 'Implement control-plane panel',
      boundary: ['agent-plugin/orca/src/panel.tsx'],
      verify: 'orca plugin check agent-plugin/orca'
    },
    ready: ['orca-plugin-panel-and-docs'],
    parallel_wave: ['orca-plugin-panel-and-docs'],
    criteria: [
      { id: 'C1', text: 'Worker passes', task: 'orca-plugin-worker-core', passed: true },
      { id: 'C2', text: 'Panel passes', task: 'orca-plugin-panel-and-docs', passed: false }
    ],
    next: 'orca-plugin-panel-and-docs: Implement control-plane panel; verify: orca plugin check agent-plugin/orca'
  },
  tasks: [
    {
      id: 'orca-plugin-worker-core',
      title: 'Implement worker core',
      checked: true,
      status: 'checked',
      dependsOn: [],
      boundary: ['agent-plugin/orca/src/worker.ts'],
      verify: 'orca plugin test agent-plugin/orca',
      expect: ''
    },
    {
      id: 'orca-plugin-panel-and-docs',
      title: 'Implement control-plane panel',
      checked: false,
      status: 'ready',
      dependsOn: ['orca-plugin-worker-core'],
      boundary: ['agent-plugin/orca/src/panel.tsx'],
      verify: 'orca plugin check agent-plugin/orca',
      expect: ''
    }
  ]
}

const PARKED_SNAPSHOT: SpecSnapshot = {
  ...RUN_SNAPSHOT,
  status: {
    ...RUN_SNAPSHOT.status,
    state: 'parked-only',
    stage: 'parked',
    task: null,
    ready: [],
    decisions: [
      {
        id: 'P1',
        title: 'Choose delivery mode',
        options: [
          { id: 'resolve', label: 'Resolve' },
          { id: 'wait', label: 'Wait' }
        ],
        recommendation: 'resolve'
      }
    ],
    next: 'Parked decision P1 awaiting user choice.'
  }
}

const UNINITIALIZED_SNAPSHOT: SpecSnapshot = {
  kind: 'uninitialized',
  workspace: {
    id: 'ws-new',
    name: 'scratch-app',
    path: '/workspace/scratch-app',
    branch: 'main',
    kind: 'folder',
    hostId: 'local'
  },
  specPyPath: '/workspace/spec/scripts/spec.py'
}

export default defineCheck({
  run: {
    requests: {
      'spec.snapshot': RUN_SNAPSHOT
    }
  },
  parked: {
    requests: {
      'spec.snapshot': PARKED_SNAPSHOT
    }
  },
  uninitialized: {
    requests: {
      'spec.snapshot': UNINITIALIZED_SNAPSHOT
    }
  }
})
