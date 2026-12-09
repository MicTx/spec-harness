import type { SpecStatusCard, SpecTaskRow, SpecTaskStatus } from './protocol'

export type ParsedTaskCard = {
  id: string
  title: string
  checked: boolean
  dependsOn: string[]
  boundary: string[]
  verify: string
  expect: string
}

function splitCsv(raw: string): string[] {
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}

function stripBackticks(raw: string): string {
  const trimmed = raw.trim()
  if (trimmed.startsWith('`') && trimmed.endsWith('`') && trimmed.length >= 2) {
    return trimmed.slice(1, -1)
  }
  return trimmed
}

export function parseTasksMarkdown(markdown: string): ParsedTaskCard[] {
  const cards: ParsedTaskCard[] = []
  let current: ParsedTaskCard | null = null

  for (const line of markdown.split(/\r?\n/)) {
    const headerMatch = /^-\s+\[([ xX])\]\s+(.+?)\s*$/.exec(line)
    if (headerMatch) {
      if (current) {
        cards.push(current)
      }
      current = {
        id: '',
        title: headerMatch[2],
        checked: headerMatch[1].toLowerCase() === 'x',
        dependsOn: [],
        boundary: [],
        verify: '',
        expect: ''
      }
      continue
    }

    if (!current) {
      continue
    }

    const fieldMatch = /^\s+-\s+([a-z-]+):\s*(.*?)\s*$/.exec(line)
    if (!fieldMatch) {
      continue
    }

    const [, key, value] = fieldMatch
    if (key === 'id') {
      current.id = value.trim()
    } else if (key === 'depends-on') {
      current.dependsOn = splitCsv(value)
    } else if (key === 'boundary') {
      current.boundary = splitCsv(value)
    } else if (key === 'verify') {
      current.verify = stripBackticks(value)
    } else if (key === 'expect') {
      current.expect = value.trim()
    }
  }

  if (current) {
    cards.push(current)
  }

  return cards.filter((card) => Boolean(card.id))
}

export function mergeTaskRows(
  parsed: ParsedTaskCard[],
  statusCard: Pick<SpecStatusCard, 'ready' | 'ready_tasks' | 'recovery'>
): SpecTaskRow[] {
  const readySet = new Set(statusCard.ready ?? [])
  const blockedSet = new Set(statusCard.recovery?.blocked ?? [])
  const readyMeta = new Map((statusCard.ready_tasks ?? []).map((item) => [item.id, item]))

  return parsed.map((card) => {
    let status: SpecTaskStatus
    if (card.checked) {
      status = 'checked'
    } else if (blockedSet.has(card.id)) {
      status = 'blocked'
    } else if (readySet.has(card.id)) {
      status = 'ready'
    } else {
      status = 'waiting'
    }

    const meta = readyMeta.get(card.id)
    return {
      id: card.id,
      title: card.title,
      checked: card.checked,
      status,
      dependsOn: card.dependsOn,
      boundary: card.boundary,
      verify: card.verify,
      expect: card.expect,
      ...(meta?.directive ? { directive: meta.directive } : {}),
      ...(meta?.conflicts_with?.length ? { conflictsWith: meta.conflicts_with } : {})
    }
  })
}
