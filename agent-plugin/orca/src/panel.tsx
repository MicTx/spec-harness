import {
  atom,
  Badge,
  Button,
  Callout,
  Card,
  Code,
  EmptyState,
  Heading,
  IconButton,
  Input,
  KeyValue,
  plugin,
  Progress,
  read,
  Row,
  Separator,
  set,
  Spinner,
  Stack,
  Tab,
  Table,
  Tabs,
  Text,
  update,
  type PanelContext,
  type Tone
} from 'orca'
import type {
  DoctorReport,
  SpecActionKind,
  SpecDecision,
  SpecSnapshot,
  SpecState
} from './protocol'

const snapshotAtom = atom<SpecSnapshot | null>(null)
const loadingAtom = atom<boolean>(true)
const activeTabAtom = atom<string>('overview')
const feedbackAtom = atom<{ tone: Tone; text: string } | null>(null)
const decisionReasonsAtom = atom<Record<string, string>>({})
const submittingDecisionAtom = atom<string | null>(null)
const doctorAtom = atom<{
  loading: boolean
  report: DoctorReport | null
  error: string | null
}>({
  loading: false,
  report: null,
  error: null
})

function stateTone(state: SpecState): Tone {
  if (state === 'delivered') {
    return 'success'
  }
  if (state === 'parked-only' || state === 'elsewhere' || state === 'push') {
    return 'warning'
  }
  if (state === 'stalled' || state === 'check-failed') {
    return 'danger'
  }
  if (state === 'no-package') {
    return 'neutral'
  }
  return 'accent'
}

async function refreshSnapshot(force = true): Promise<void> {
  set(loadingAtom, true)
  try {
    const next = await plugin.request('spec.snapshot', { force })
    set(snapshotAtom, next)
  } catch (err: unknown) {
    set(feedbackAtom, {
      tone: 'danger',
      text: err instanceof Error ? err.message : String(err)
    })
  } finally {
    set(loadingAtom, false)
  }
}

async function refreshDoctor(): Promise<void> {
  set(doctorAtom, { ...read(doctorAtom), loading: true, error: null })
  try {
    const res = await plugin.request('spec.doctor')
    if (!res.ok || !res.report) {
      set(doctorAtom, {
        loading: false,
        report: null,
        error: res.error || 'Doctor check failed.'
      })
      return
    }
    set(doctorAtom, { loading: false, report: res.report, error: null })
  } catch (err: unknown) {
    set(doctorAtom, {
      loading: false,
      report: null,
      error: err instanceof Error ? err.message : String(err)
    })
  }
}

async function runAction(action: SpecActionKind, taskId?: string): Promise<void> {
  try {
    const res = await plugin.request(
      'spec.runAction',
      taskId ? { action, taskId } : { action }
    )
    if (!res.ok) {
      set(feedbackAtom, {
        tone: 'danger',
        text: res.error || `Failed to launch ${action}`
      })
      return
    }
    set(feedbackAtom, {
      tone: 'success',
      text: `Dispatched ${action}${taskId ? ` (${taskId})` : ''} in Orca terminal.`
    })
  } catch (err: unknown) {
    set(feedbackAtom, {
      tone: 'danger',
      text: err instanceof Error ? err.message : String(err)
    })
  }
}

async function openWorktree(workspaceId: string | null, path?: string): Promise<void> {
  try {
    const payload: { workspaceId?: string; path?: string } = {}
    if (workspaceId) {
      payload.workspaceId = workspaceId
    }
    if (path) {
      payload.path = path
    }
    const res = await plugin.request('spec.openWorkspace', payload)
    if (!res.ok) {
      set(feedbackAtom, {
        tone: 'warning',
        text: res.error || 'Could not focus target worktree.'
      })
    }
  } catch (err: unknown) {
    set(feedbackAtom, {
      tone: 'danger',
      text: err instanceof Error ? err.message : String(err)
    })
  }
}

async function openSpecFile(slug: string): Promise<void> {
  try {
    const res = await plugin.request('spec.openFile', {
      relativePath: `.spec/specs/${slug}/spec.md`
    })
    if (!res.ok) {
      set(feedbackAtom, {
        tone: 'warning',
        text: res.error || 'Could not open spec.md.'
      })
    }
  } catch (err: unknown) {
    set(feedbackAtom, {
      tone: 'danger',
      text: err instanceof Error ? err.message : String(err)
    })
  }
}

async function submitDecision(decision: SpecDecision, choice: string): Promise<void> {
  const reason = (read(decisionReasonsAtom)[decision.id] ?? '').trim()
  if (!reason || /[\r\n]/.test(reason)) {
    set(feedbackAtom, {
      tone: 'warning',
      text: `Enter a non-empty single-line reason for ${decision.id} first.`
    })
    return
  }
  set(submittingDecisionAtom, decision.id)
  try {
    const res = await plugin.request('spec.decide', {
      decisionId: decision.id,
      choice,
      reason
    })
    if (!res.ok) {
      set(feedbackAtom, {
        tone: 'danger',
        text: res.error || `Failed to resolve ${decision.id}.`
      })
      return
    }
    if (res.snapshot) {
      set(snapshotAtom, res.snapshot)
    }
    update(decisionReasonsAtom, (prev) => {
      const next = { ...prev }
      delete next[decision.id]
      return next
    })
    set(feedbackAtom, {
      tone: 'success',
      text: `Recorded ${decision.id} (${choice}).`
    })
  } catch (err: unknown) {
    set(feedbackAtom, {
      tone: 'danger',
      text: err instanceof Error ? err.message : String(err)
    })
  } finally {
    set(submittingDecisionAtom, null)
  }
}

function DoctorSection() {
  const doc = read(doctorAtom)
  return (
    <Stack gap="sm">
      <Row gap="xs" justify="between" align="center">
        <Row gap="xs">
          <Button
            size="sm"
            variant="outline"
            icon="refresh"
            disabled={doc.loading}
            onPress={() => void refreshDoctor()}
          >
            {doc.loading ? 'Running...' : 'Run doctor'}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            icon="wrench"
            onPress={() => void runAction('doctor-fix')}
          >
            Run doctor --fix
          </Button>
        </Row>
        {doc.report ? (
          <Badge tone={doc.report.passed ? 'success' : 'danger'}>
            {doc.report.passed ? 'healthy' : 'issues'}
          </Badge>
        ) : null}
      </Row>

      {doc.error ? (
        <Callout tone="danger" title="Doctor error" icon="error">
          {doc.error}
        </Callout>
      ) : null}

      {doc.loading && !doc.report ? <Spinner label="Running Spec doctor" /> : null}

      {doc.report ? (
        <Stack gap="sm">
          {doc.report.legacy_git_hooks.length > 0 ? (
            <Callout tone="warning" title="Legacy Spec Git hooks detected" icon="warning">
              {doc.report.legacy_git_hooks.join(', ')}
            </Callout>
          ) : null}

          {doc.report.non_v3_active.length > 0 ? (
            <Callout tone="warning" title="Non-v3 active packages" icon="warning">
              {doc.report.non_v3_active.join(', ')}
            </Callout>
          ) : null}

          <Table
            label="Host hooks health"
            columns={[
              { key: 'host', label: 'Host', width: 'sm' },
              { key: 'healthy', label: 'Status', width: 'sm' },
              { key: 'issues', label: 'Details', width: 'auto' }
            ]}
            rows={doc.report.hosts.map((h) => ({
              key: h.host,
              cells: {
                host: h.host,
                healthy: h.healthy ? 'healthy' : 'unhealthy',
                issues: h.issues?.length ? h.issues.join('; ') : 'ok'
              }
            }))}
            emptyText="No host adapters detected."
            maxHeight="sm"
          />

          <KeyValue
            label="Repository hygiene"
            items={[
              {
                label: 'Hygiene',
                value: doc.report.hygiene.applicable
                  ? doc.report.hygiene.clean
                    ? 'clean'
                    : 'needs repair'
                  : 'not applicable',
                tone: doc.report.hygiene.clean ? 'success' : 'warning'
              }
            ]}
          />
        </Stack>
      ) : !doc.loading && !doc.error ? (
        <Text muted size="sm">
          Click Run doctor to inspect host session hooks, legacy Git hooks, and repository hygiene.
        </Text>
      ) : null}
    </Stack>
  )
}

export function setup(ctx: PanelContext): void {
  ctx.subscriptions.push(
    plugin.on('spec.updated', (next) => {
      set(snapshotAtom, next)
      set(loadingAtom, false)
    })
  )
  void refreshSnapshot(true)
}

export default function Panel() {
  const snap = read(snapshotAtom)
  const isLoading = read(loadingAtom)
  const feedback = read(feedbackAtom)
  const tab = read(activeTabAtom)
  const reasons = read(decisionReasonsAtom)
  const busyDecision = read(submittingDecisionAtom)

  const feedbackBanner = feedback ? (
    <Callout tone={feedback.tone} icon={feedback.tone === 'danger' ? 'error' : 'info'}>
      <Row justify="between" align="center" gap="xs">
        <Text size="xs">{feedback.text}</Text>
        <IconButton
          icon="close"
          label="Dismiss message"
          size="xs"
          variant="ghost"
          onPress={() => set(feedbackAtom, null)}
        />
      </Row>
    </Callout>
  ) : null

  if (!snap && isLoading) {
    return (
      <Stack gap="md">
        <Spinner label="Loading Spec Harness" />
      </Stack>
    )
  }

  if (!snap || snap.kind === 'no-workspace') {
    return (
      <Stack gap="md">
        {feedbackBanner}
        <EmptyState
          icon="folder"
          title="No active workspace"
          description="Focus a local Git repository or worktree in Orca to inspect Spec Harness status."
        />
      </Stack>
    )
  }

  if (snap.kind === 'remote-unsupported') {
    return (
      <Stack gap="md">
        <Row justify="between" align="center">
          <Heading level={2}>{snap.workspace.name}</Heading>
          <Badge tone="neutral">remote</Badge>
        </Row>
        {feedbackBanner}
        <Callout tone="warning" title="Remote or WSL workspace" icon="globe">
          <Stack gap="xs">
            <Text size="sm">{snap.reason}</Text>
            <Code block>python3 scripts/spec.py status</Code>
          </Stack>
        </Callout>
      </Stack>
    )
  }

  if (snap.kind === 'uninitialized') {
    return (
      <Stack gap="md">
        <Row justify="between" align="center">
          <Heading level={2}>{snap.workspace.name}</Heading>
          <Row gap="xs" align="center">
            <Badge tone="neutral">uninitialized</Badge>
            <IconButton
              icon="refresh"
              label="Refresh Spec status"
              size="sm"
              variant="ghost"
              onPress={() => void refreshSnapshot(true)}
            />
          </Row>
        </Row>
        {feedbackBanner}
        <EmptyState
          icon="package"
          title="No .spec/specs tree in this workspace"
          description="Use /spec <goal> in your agent session or inspect host hooks below."
        >
          <Code block>{`python3 ${snap.specPyPath ?? 'scripts/spec.py'} --root . status`}</Code>
        </EmptyState>
        <Separator />
        <DoctorSection />
      </Stack>
    )
  }

  if (snap.kind === 'error') {
    return (
      <Stack gap="md">
        <Row justify="between" align="center">
          <Heading level={2}>{snap.workspace.name}</Heading>
          <IconButton
            icon="refresh"
            label="Refresh Spec status"
            size="sm"
            variant="ghost"
            onPress={() => void refreshSnapshot(true)}
          />
        </Row>
        {feedbackBanner}
        <Callout tone="danger" title="Unable to load Spec status" icon="error">
          {snap.message}
        </Callout>
      </Stack>
    )
  }

  const { status, tasks } = snap
  const criteriaList = status.criteria ?? []
  const passedCriteria = criteriaList.filter((c) => c.passed).length
  const checkedTasks = tasks.filter((t) => t.checked).length
  const decisions = status.decisions ?? []
  const readyTasks = tasks.filter((t) => t.status === 'ready')

  return (
    <Stack gap="md">
      <Row justify="between" align="center" gap="xs">
        <Stack gap="none">
          <Heading level={2}>{status.slug || snap.workspace.name}</Heading>
          <Text muted size="xs">
            {snap.workspace.name}
            {snap.workspace.branch ? ` · ${snap.workspace.branch}` : ''}
          </Text>
        </Stack>
        <Row gap="xs" align="center">
          <Badge tone={stateTone(status.state)}>{status.state}</Badge>
          <IconButton
            icon="refresh"
            label="Refresh Spec status"
            size="sm"
            variant="ghost"
            onPress={() => void refreshSnapshot(true)}
          />
        </Row>
      </Row>

      {feedbackBanner}

      {status.state === 'elsewhere' ? (
        <Stack gap="sm">
          <Callout tone="warning" title="Active package in another worktree" icon="branch">
            <Stack gap="xs">
              <Text size="sm">{status.next}</Text>
              <Button
                size="sm"
                icon="open-external"
                onPress={() => void openWorktree(snap.targetWorkspaceId, status.worktree)}
              >
                Open worktree
              </Button>
            </Stack>
          </Callout>
          <DoctorSection />
        </Stack>
      ) : status.state === 'no-package' ? (
        <Tabs
          label="Spec Harness views"
          value={tab === 'tasks' ? 'overview' : tab}
          onChange={(nextTab) => {
            set(activeTabAtom, nextTab)
            if (nextTab === 'doctor' && !read(doctorAtom).report && !read(doctorAtom).loading) {
              void refreshDoctor()
            }
          }}
        >
          <Tab value="overview" label="Overview" icon="package">
            <Stack gap="sm">
              <EmptyState
                icon="branch"
                title="No package binds this branch"
                description={status.next}
              />
              {status.packages && status.packages.length > 0 ? (
                <Table
                  label="Known packages"
                  columns={[
                    { key: 'slug', label: 'Package', width: 'auto' },
                    { key: 'state', label: 'State', width: 'xs' },
                    { key: 'tasks', label: 'Tasks', width: 'xs', align: 'end' }
                  ]}
                  rows={status.packages.slice(0, 20).map((pkg) => ({
                    key: pkg.slug,
                    cells: {
                      slug: pkg.slug,
                      state: pkg.archived ? 'archived' : 'active',
                      tasks: `${pkg.tasks.checked}/${pkg.tasks.total}`
                    }
                  }))}
                  maxHeight="sm"
                />
              ) : null}
            </Stack>
          </Tab>
          <Tab value="doctor" label="Doctor" icon="wrench">
            <DoctorSection />
          </Tab>
        </Tabs>
      ) : (
        <Tabs
          label="Spec Harness views"
          value={tab}
          onChange={(nextTab) => {
            set(activeTabAtom, nextTab)
            if (nextTab === 'doctor' && !read(doctorAtom).report && !read(doctorAtom).loading) {
              void refreshDoctor()
            }
          }}
        >
          <Tab value="overview" label="Overview" icon="package">
            <Stack gap="sm">
              {status.goal ? (
                <Text size="sm" weight="medium">
                  {status.goal}
                </Text>
              ) : null}

              <Callout
                tone={
                  status.state === 'stalled' || status.state === 'check-failed'
                    ? 'danger'
                    : status.state === 'parked-only' || status.state === 'push'
                      ? 'warning'
                      : status.state === 'delivered'
                        ? 'success'
                        : 'accent'
                }
                title={`Next (${status.state})`}
                icon="next"
              >
                {status.next}
              </Callout>

              {status.recovery?.directive ? (
                <Callout tone="warning" title="Recovery directive" icon="warning">
                  {status.recovery.directive}
                </Callout>
              ) : null}

              {status.reset_recommended ? (
                <Callout tone="warning" title="Fresh session recommended" icon="refresh">
                  High session churn detected; hand off to a fresh session and run spec.py next.
                </Callout>
              ) : null}

              {(tasks.length > 0 || criteriaList.length > 0) ? (
                <Card title="Progress">
                  <Stack gap="xs">
                    {tasks.length > 0 ? (
                      <Stack gap="none">
                        <Text size="xs" muted>
                          Tasks: {checkedTasks}/{tasks.length}
                        </Text>
                        <Progress
                          label="Tasks progress"
                          labelHidden
                          value={Math.round((checkedTasks / tasks.length) * 100)}
                        />
                      </Stack>
                    ) : null}
                    {criteriaList.length > 0 ? (
                      <Stack gap="none">
                        <Text size="xs" muted>
                          Criteria: {passedCriteria}/{criteriaList.length}
                        </Text>
                        <Progress
                          label="Criteria progress"
                          labelHidden
                          value={Math.round((passedCriteria / criteriaList.length) * 100)}
                        />
                      </Stack>
                    ) : null}
                  </Stack>
                </Card>
              ) : null}

              {decisions.length > 0 ? (
                <Stack gap="xs">
                  <Heading level={3}>Parked Decisions</Heading>
                  {decisions.map((decision) => {
                    const options =
                      decision.options && decision.options.length > 0
                        ? decision.options
                        : [
                            { id: 'resolve', label: 'Resolve' },
                            { id: 'wait', label: 'Wait' }
                          ]
                    return (
                      <Card
                        key={decision.id}
                        title={decision.id}
                        description={
                          decision.title || decision.question || decision.summary || undefined
                        }
                      >
                        <Stack gap="xs">
                          <Input
                            label={`Reason for ${decision.id}`}
                            placeholder="Required single-line reason..."
                            value={reasons[decision.id] ?? ''}
                            disabled={busyDecision === decision.id}
                            onChange={(val) =>
                              update(decisionReasonsAtom, (prev) => ({
                                ...prev,
                                [decision.id]: val
                              }))
                            }
                          />
                          <Row gap="xs" wrap>
                            {options.map((opt) => (
                              <Button
                                key={opt.id}
                                size="sm"
                                variant={opt.id === decision.recommendation ? 'solid' : 'outline'}
                                disabled={busyDecision === decision.id}
                                onPress={() => void submitDecision(decision, opt.id)}
                              >
                                {opt.label || opt.id}
                              </Button>
                            ))}
                          </Row>
                        </Stack>
                      </Card>
                    )
                  })}
                </Stack>
              ) : null}

              <Row gap="xs" wrap>
                {status.task?.id ? (
                  <Button
                    size="sm"
                    variant="solid"
                    icon="play"
                    onPress={() => void runAction('verify', status.task?.id)}
                  >
                    Verify {status.task.id}
                  </Button>
                ) : null}

                {status.state !== 'delivered' && status.state !== 'push' ? (
                  <Button
                    size="sm"
                    variant="outline"
                    icon="check"
                    onPress={() => void runAction('check-only')}
                  >
                    Check (preflight)
                  </Button>
                ) : null}

                {status.state === 'deliver' ||
                status.state === 'run' ||
                status.state === 'check-failed' ? (
                  <Button
                    size="sm"
                    variant="outline"
                    icon="package"
                    onPress={() => void runAction('check')}
                  >
                    Check & Deliver
                  </Button>
                ) : null}

                {status.state === 'push' ? (
                  <Button
                    size="sm"
                    variant="solid"
                    tone="accent"
                    icon="upload"
                    onPress={() => void runAction('push')}
                  >
                    Push
                  </Button>
                ) : null}

                {!status.archived && status.slug ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    icon="file-text"
                    onPress={() => void openSpecFile(status.slug)}
                  >
                    Open spec.md
                  </Button>
                ) : null}
              </Row>

              {criteriaList.length > 0 ? (
                <KeyValue
                  label="Criteria"
                  items={criteriaList.map((c) => ({
                    label: `${c.id} (${c.task})`,
                    value: `${c.passed ? 'PASS' : 'PENDING'} · ${c.text}`,
                    tone: c.passed ? 'success' : 'neutral'
                  }))}
                />
              ) : null}
            </Stack>
          </Tab>

          <Tab value="tasks" label="Tasks" icon="layers">
            <Stack gap="sm">
              {(status.parallel_wave?.length ?? 0) >= 2 ? (
                <Callout tone="accent" title="Parallel wave ready" icon="layers">
                  {status.parallel_wave?.join(', ')}
                </Callout>
              ) : null}

              <Table
                label="Package tasks"
                columns={[
                  { key: 'id', label: 'Task', width: 'sm' },
                  { key: 'status', label: 'Status', width: 'xs' },
                  { key: 'title', label: 'Title', width: 'auto' },
                  { key: 'dependsOn', label: 'Depends', width: 'sm', hideBelow: 'sm' }
                ]}
                rows={tasks.map((t) => ({
                  key: t.id,
                  cells: {
                    id: t.id,
                    status: t.status,
                    title: t.title,
                    dependsOn: t.dependsOn.length > 0 ? t.dependsOn.join(', ') : '-'
                  }
                }))}
                emptyText="No tasks parsed from tasks.md."
                maxHeight="md"
              />

              {readyTasks.length > 0 ? (
                <Row gap="xs" wrap>
                  {readyTasks.map((t) => (
                    <Button
                      key={t.id}
                      size="sm"
                      variant="outline"
                      icon="play"
                      onPress={() => void runAction('verify', t.id)}
                    >
                      Verify {t.id}
                    </Button>
                  ))}
                </Row>
              ) : null}
            </Stack>
          </Tab>

          <Tab value="doctor" label="Doctor" icon="wrench">
            <DoctorSection />
          </Tab>
        </Tabs>
      )}
    </Stack>
  )
}
