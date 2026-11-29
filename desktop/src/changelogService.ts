/**
 * 更新日志取数服务（主进程）。
 *
 * 与自动更新共用同一条镜像链与主机白名单（`updateSources`），因此不新写域名表；
 * 仅在用户打开「关于与更新」时懒加载一次，成功后在进程内缓存。
 *
 * 与 `updater.ts` 的分工：那边绑 Windows 自动更新语义（NSIS、安装、备份），
 * 这边是三平台都能看的只读数据，故不随 `UpdateService.init()` 的 Windows-only 早退。
 */

import { app, net } from 'electron'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { changelogUrl, parseChangelogPayload, type ChangelogPayload } from './changelog'
import { buildSourceList, isAllowedUpdateHost, type UpdateSource } from './updateSources'

const FETCH_TIMEOUT_MS = 8_000
const CACHE_TTL_MS = 30 * 60 * 1000

export type ChangelogResult =
  | { ok: true; payload: ChangelogPayload; sourceId: string }
  | { ok: false; error: 'unavailable' }

export class ChangelogService {
  private readonly sources: UpdateSource[]
  private readonly allowLoopback: boolean
  private readonly logPath: string
  private cache: { at: number; payload: ChangelogPayload; sourceId: string } | undefined
  private inflight: Promise<ChangelogResult> | undefined

  constructor() {
    const override = app.isPackaged ? undefined : process.env.DPROMPT_UPDATE_BASE_URL?.trim()
    const devOverride = override === '' ? undefined : override
    this.allowLoopback = !app.isPackaged && devOverride !== undefined
    this.sources = buildSourceList(devOverride)
    this.logPath = path.join(app.getPath('logs'), 'updater.log')
  }

  async get(): Promise<ChangelogResult> {
    const cached = this.cache
    if (cached !== undefined && Date.now() - cached.at < CACHE_TTL_MS) {
      return { ok: true, payload: cached.payload, sourceId: cached.sourceId }
    }
    if (this.inflight !== undefined) return this.inflight

    this.inflight = this.resolve().finally(() => {
      this.inflight = undefined
    })
    return this.inflight
  }

  private async resolve(): Promise<ChangelogResult> {
    for (const source of this.sources) {
      const url = changelogUrl(source.baseUrl)
      if (!isAllowedUpdateHost(url, this.allowLoopback)) {
        this.log('warn', `拒绝非白名单主机：${url}`)
        continue
      }
      try {
        // 与 updater 一致用 Electron net：走 Chromium 网络栈，尊重系统代理。
        const response = await net.fetch(url, {
          signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
          headers: { accept: 'application/json' },
        })
        if (!response.ok) {
          this.log('info', `${source.id} 无 changelog：HTTP ${response.status}`)
          continue
        }

        const payload = parseChangelogPayload(await response.text())
        if (payload === null) {
          this.log('warn', `${source.id} 的 changelog.json 结构非法，跳过`)
          continue
        }

        this.cache = { at: Date.now(), payload, sourceId: source.id }
        this.log('info', `更新日志源=${source.id}，${payload.versions.length} 个版本`)
        return { ok: true, payload, sourceId: source.id }
      } catch (error) {
        this.log('info', `${source.id} 取 changelog 失败：${this.describe(error)}`)
      }
    }
    return { ok: false, error: 'unavailable' }
  }

  private describe(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  private log(level: 'info' | 'warn', message: string): void {
    const line = `${new Date().toISOString()} [${level}] [changelog] ${message}\n`
    try {
      // 轮转交给 updater.prepareLog（启动时按大小转 .1），这里只负责追加。
      fs.appendFileSync(this.logPath, line, { encoding: 'utf8' })
    } catch {
      // 日志不可写不应影响取数
    }
    if (!app.isPackaged) process.stderr.write(line)
  }
}
