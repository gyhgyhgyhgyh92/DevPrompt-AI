/**
 * 更新日志载荷的解析与限额（纯函数，不 import electron，便于 `node --test`）。
 *
 * 数据来自 `updates` 预发布的 `changelog.json`（与 `latest.yml` 同目录），由
 * `scripts/build-changelog.mjs` 从 release-please 生成的 `CHANGELOG.md` 转出。
 * 网络、镜像回退与缓存见 `changelogService.ts`。
 */

/** 与 scripts/build-changelog.mjs 的 SCHEMA 对齐。 */
export const CHANGELOG_SCHEMA = 1
/** 展示上限：超出截断而不是报错——历史再长也不该让面板不可用。 */
export const MAX_VERSIONS = 50
export const MAX_ITEMS_PER_SECTION = 30
/** 载荷字节上限（信任边界）：异常文件直接判非法，避免撑爆内存。 */
export const MAX_PAYLOAD_BYTES = 256 * 1024

export interface ChangelogSection {
  kind: string
  items: string[]
}

export interface ChangelogVersion {
  version: string
  date: string
  sections: ChangelogSection[]
}

export interface ChangelogPayload {
  schema: number
  generatedAt: string
  versions: ChangelogVersion[]
}

const VERSION_RE = /^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?$/
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

function asText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function readSection(raw: unknown): ChangelogSection | null {
  const record = asRecord(raw)
  if (record === null) return null
  const kind = asText(record.kind)
  if (kind === '' || !Array.isArray(record.items)) return null

  const items: string[] = []
  for (const entry of record.items) {
    const text = asText(entry)
    if (text === '') continue
    items.push(text)
    if (items.length >= MAX_ITEMS_PER_SECTION) break
  }
  return items.length === 0 ? null : { kind, items }
}

function readVersion(raw: unknown): ChangelogVersion | null {
  const record = asRecord(raw)
  if (record === null) return null

  const version = asText(record.version)
  if (!VERSION_RE.test(version)) return null
  if (!Array.isArray(record.sections)) return null

  const sections: ChangelogSection[] = []
  for (const rawSection of record.sections) {
    const section = readSection(rawSection)
    if (section !== null) sections.push(section)
  }
  if (sections.length === 0) return null

  const date = asText(record.date)
  return { version, date: DATE_RE.test(date) ? date : '', sections }
}

/**
 * 解析 `changelog.json`；任何结构异常返回 `null`（调用方按「不可用」降级）。
 *
 * 只做严格校验与截断，不做补全：宁可少显示，也不展示来路不明的文本。
 */
export function parseChangelogPayload(text: string): ChangelogPayload | null {
  if (text.trim() === '') return null
  if (Buffer.byteLength(text, 'utf8') > MAX_PAYLOAD_BYTES) return null

  let raw: unknown
  try {
    raw = JSON.parse(text)
  } catch {
    return null
  }

  const record = asRecord(raw)
  if (record === null) return null
  if (record.schema !== CHANGELOG_SCHEMA) return null
  if (!Array.isArray(record.versions)) return null

  const versions: ChangelogVersion[] = []
  for (const rawVersion of record.versions) {
    const version = readVersion(rawVersion)
    if (version !== null) versions.push(version)
    if (versions.length >= MAX_VERSIONS) break
  }
  if (versions.length === 0) return null

  return {
    schema: CHANGELOG_SCHEMA,
    generatedAt: asText(record.generatedAt),
    versions,
  }
}

/** 同源 URL 拼接：baseUrl 末尾必带 `/`（由 `buildSourceList` 保证）。 */
export function changelogUrl(baseUrl: string): string {
  return `${baseUrl}changelog.json`
}
