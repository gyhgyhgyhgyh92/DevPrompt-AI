#!/usr/bin/env node
/**
 * 把 release-please 生成的 CHANGELOG.md 转成桌面端消费的 changelog.json。
 *
 * 用法：
 *   node scripts/build-changelog.mjs <CHANGELOG.md> <out.json>
 *
 * 为什么需要转换：桌面端不引入 markdown 渲染依赖（避免 react-markdown 这类新依赖），
 * 只渲染结构化数据；同时把分节标题归一成稳定 kind，供前端做多语言映射。
 *
 * 输入格式由 release-please 的 changelog-sections 固定（见 release-please-config.json），
 * 分节标题是确定值；未知标题不会被丢弃，而是按标题自身生成 kind。
 *
 * 纪律：解析不到任何版本条目即非零退出——空产物会让客户端误以为「没有更新历史」。
 */

import { readFileSync, writeFileSync } from 'node:fs'

/** release-please 的分节标题 → 前端可映射的稳定 kind。 */
const SECTION_KINDS = {
  Features: 'feat',
  'Bug Fixes': 'fix',
  'Performance Improvements': 'perf',
  'Code Refactoring': 'refactor',
  Documentation: 'docs',
  'Miscellaneous Chores': 'chore',
  Tests: 'test',
  'Continuous Integration': 'ci',
  Styles: 'style',
  'Build System': 'build',
  '⚠ BREAKING CHANGES': 'breaking',
}

/** schema 版本，与桌面端 parseChangelogPayload 的校验值对齐。 */
const SCHEMA = 1

function fail(message) {
  console.error(`[build-changelog] ${message}`)
  process.exit(1)
}

/** markdown 链接/加粗折叠成纯文本：前端不渲染 markdown，残留标记会原样显示。 */
function stripMarkdown(text) {
  return text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\*\*/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

/** 去掉 release-please 追加的尾部 commit / PR 链接括号。 */
function stripTrailingLinks(text) {
  return text
    .replace(/\s*\(\[[0-9a-f]{7,40}\]\([^)]*\)\)\s*$/i, '')
    .replace(/\s*\(\[#\d+\]\([^)]*\)\)\s*$/, '')
    .trim()
}

function itemText(raw) {
  return stripMarkdown(stripTrailingLinks(raw.replace(/^\s*[*-]\s+/, '')))
}

/** 未知分节标题退化成自身的小写滑动连字符形态，保证前端有稳定 key。 */
function kindOf(title) {
  const mapped = SECTION_KINDS[title]
  if (mapped !== undefined) return mapped
  return title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

/** `## [0.4.0](url) (2026-12-01)` / `## 0.4.0 (2026-12-01)` / `## [0.4.0] - 2026-12-01` */
function parseVersionHeading(line) {
  const withoutHash = line.replace(/^##\s+/, '').trim()
  const versionMatch = /^\[?v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\]?/.exec(withoutHash)
  if (versionMatch === null) return null
  const version = versionMatch[1]
  const dateMatch = /(\d{4}-\d{2}-\d{2})/.exec(withoutHash)
  return { version, date: dateMatch === null ? '' : dateMatch[1] }
}

function parse(markdown) {
  const versions = []
  let version = null
  let section = null

  for (const line of markdown.split(/\r?\n/)) {
    if (/^##\s+/.test(line)) {
      const heading = parseVersionHeading(line)
      if (heading === null) {
        version = null
        section = null
        continue
      }
      version = { version: heading.version, date: heading.date, sections: [] }
      versions.push(version)
      section = null
      continue
    }

    if (version === null) continue

    if (/^###\s+/.test(line)) {
      const title = line.replace(/^###\s+/, '').trim()
      section = { kind: kindOf(title), items: [] }
      version.sections.push(section)
      continue
    }

    if (section === null) continue

    if (/^\s*[*-]\s+/.test(line)) {
      const text = itemText(line)
      if (text !== '') section.items.push(text)
      continue
    }

    // 条目续行（release-please 偶尔换行）：并回上一条，避免半句丢失
    const trimmed = line.trim()
    if (trimmed !== '' && !trimmed.startsWith('#') && section.items.length > 0) {
      const last = section.items.length - 1
      section.items[last] = `${section.items[last]} ${stripMarkdown(trimmed)}`.trim()
    }
  }

  return versions.filter((entry) => entry.sections.some((group) => group.items.length > 0))
}

const [inputPath, outputPath] = process.argv.slice(2)
if (!inputPath || !outputPath) {
  fail('用法：node scripts/build-changelog.mjs <CHANGELOG.md> <out.json>')
}

let markdown
try {
  markdown = readFileSync(inputPath, 'utf8')
} catch (error) {
  fail(`读取失败：${inputPath}（${error instanceof Error ? error.message : String(error)}）`)
}

const versions = parse(markdown)
if (versions.length === 0) {
  fail(`未解析到任何版本条目：${inputPath}`)
}

const payload = {
  schema: SCHEMA,
  generatedAt: new Date().toISOString(),
  versions,
}

writeFileSync(outputPath, `${JSON.stringify(payload, null, 2)}\n`, 'utf8')
const itemCount = versions.reduce(
  (total, entry) => total + entry.sections.reduce((sum, group) => sum + group.items.length, 0),
  0,
)
console.log(
  `[build-changelog] OK ${versions.length} 个版本 / ${itemCount} 条 → ${outputPath}` +
    `（最新 v${versions[0].version}）`,
)
