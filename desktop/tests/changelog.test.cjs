const test = require('node:test')
const assert = require('node:assert/strict')

const {
  changelogUrl,
  parseChangelogPayload,
  MAX_VERSIONS,
  MAX_ITEMS_PER_SECTION,
  MAX_PAYLOAD_BYTES,
} = require('../dist/changelog.js')

const VALID = {
  schema: 1,
  generatedAt: '2026-11-29T00:00:00.000Z',
  versions: [
    {
      version: '0.3.0',
      date: '2026-11-27',
      sections: [
        { kind: 'feat', items: ['desktop: 接入 Windows 自动更新'] },
        { kind: 'fix', items: ['desktop: 修复体积翻倍'] },
      ],
    },
  ],
}

const text = (value) => JSON.stringify(value)

test('changelogUrl：与镜像源拼接 changelog.json', () => {
  assert.equal(
    changelogUrl('https://ghfast.top/https://github.com/o/r/releases/download/updates/'),
    'https://ghfast.top/https://github.com/o/r/releases/download/updates/changelog.json',
  )
})

test('parseChangelogPayload：合法载荷原样保留', () => {
  const payload = parseChangelogPayload(text(VALID))
  assert.notEqual(payload, null)
  assert.equal(payload.schema, 1)
  assert.equal(payload.versions.length, 1)
  assert.equal(payload.versions[0].version, '0.3.0')
  assert.equal(payload.versions[0].date, '2026-11-27')
  assert.deepEqual(
    payload.versions[0].sections.map((s) => s.kind),
    ['feat', 'fix'],
  )
})

test('parseChangelogPayload：空文本 / 非 JSON / 非对象一律拒绝', () => {
  assert.equal(parseChangelogPayload(''), null)
  assert.equal(parseChangelogPayload('   '), null)
  assert.equal(parseChangelogPayload('not json'), null)
  assert.equal(parseChangelogPayload('[]'), null)
  assert.equal(parseChangelogPayload('null'), null)
})

test('parseChangelogPayload：schema 不匹配即拒绝（防旧/新格式误读）', () => {
  assert.equal(parseChangelogPayload(text({ ...VALID, schema: 2 })), null)
  assert.equal(parseChangelogPayload(text({ versions: VALID.versions })), null)
})

test('parseChangelogPayload：versions 缺失或非数组即拒绝', () => {
  assert.equal(parseChangelogPayload(text({ schema: 1 })), null)
  assert.equal(parseChangelogPayload(text({ schema: 1, versions: {} })), null)
  assert.equal(parseChangelogPayload(text({ schema: 1, versions: [] })), null)
})

test('parseChangelogPayload：非法版本号被跳过，其余保留', () => {
  const payload = parseChangelogPayload(
    text({
      ...VALID,
      versions: [
        { version: 'latest', date: '', sections: [{ kind: 'feat', items: ['x'] }] },
        { version: '0.4.0', date: '', sections: [{ kind: 'feat', items: ['y'] }] },
      ],
    }),
  )
  assert.notEqual(payload, null)
  assert.deepEqual(
    payload.versions.map((v) => v.version),
    ['0.4.0'],
  )
})

test('parseChangelogPayload：空分节 / 空条目的版本不展示', () => {
  const payload = parseChangelogPayload(
    text({
      ...VALID,
      versions: [
        { version: '0.4.0', date: '', sections: [{ kind: 'feat', items: [] }] },
        { version: '0.5.0', date: '', sections: [{ kind: '', items: ['x'] }] },
        { version: '0.6.0', date: '', sections: [{ kind: 'feat', items: ['  ', 'ok'] }] },
      ],
    }),
  )
  assert.deepEqual(
    payload.versions.map((v) => v.version),
    ['0.6.0'],
  )
  assert.deepEqual(payload.versions[0].sections[0].items, ['ok'])
})

test('parseChangelogPayload：日期非法时留空，不拖累整条', () => {
  const payload = parseChangelogPayload(
    text({
      ...VALID,
      versions: [{ version: '0.4.0', date: '2026/11/29', sections: [{ kind: 'feat', items: ['x'] }] }],
    }),
  )
  assert.equal(payload.versions[0].date, '')
})

test('parseChangelogPayload：条目与版本数按上限截断', () => {
  const many = Array.from({ length: MAX_ITEMS_PER_SECTION + 5 }, (_, i) => `item-${i}`)
  const payload = parseChangelogPayload(
    text({
      schema: 1,
      versions: Array.from({ length: MAX_VERSIONS + 5 }, (_, i) => ({
        version: `0.${i}.0`,
        date: '',
        sections: [{ kind: 'feat', items: many }],
      })),
    }),
  )
  assert.equal(payload.versions.length, MAX_VERSIONS)
  assert.equal(payload.versions[0].sections[0].items.length, MAX_ITEMS_PER_SECTION)
})

test('parseChangelogPayload：超字节上限即拒绝', () => {
  const huge = text({ ...VALID, padding: 'x'.repeat(MAX_PAYLOAD_BYTES) })
  assert.ok(Buffer.byteLength(huge, 'utf8') > MAX_PAYLOAD_BYTES)
  assert.equal(parseChangelogPayload(huge), null)
})

test('parseChangelogPayload：多余字段被忽略（向前兼容）', () => {
  const payload = parseChangelogPayload(text({ ...VALID, extra: { a: 1 } }))
  assert.notEqual(payload, null)
  assert.equal(payload.versions.length, 1)
})
