import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  checkForUpdates,
  downloadUpdate,
  getChangelog,
  getUpdateState,
  isUpdateSupported,
} from '../../api/desktopUpdate'
import { AboutPanel } from './AboutPanel'

vi.mock('../../api/desktopUpdate', () => ({
  isUpdateSupported: vi.fn(() => true),
  getChangelog: vi.fn(async () => ({
    ok: true,
    sourceId: 'ghfast',
    payload: {
      schema: 1,
      generatedAt: '2026-11-29T00:00:00.000Z',
      versions: [
        {
          version: '0.3.0',
          date: '2026-11-27',
          sections: [{ kind: 'feat', items: ['desktop: 接入 Windows 自动更新'] }],
        },
      ],
    },
  })),
  getUpdateState: vi.fn(async () => ({
    phase: 'idle',
    currentVersion: '0.2.0',
    supported: true,
  })),
  subscribeUpdateState: vi.fn(() => () => undefined),
  checkForUpdates: vi.fn(async () => ({
    phase: 'up-to-date',
    currentVersion: '0.2.0',
    supported: true,
  })),
  downloadUpdate: vi.fn(async () => ({
    phase: 'downloading',
    currentVersion: '0.2.0',
    supported: true,
  })),
  installUpdate: vi.fn(async () => ({
    phase: 'installing',
    currentVersion: '0.2.0',
    supported: true,
  })),
  dismissUpdate: vi.fn(async () => ({
    phase: 'idle',
    currentVersion: '0.2.0',
    supported: true,
  })),
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('AboutPanel 关于与更新', () => {
  it('展示当前版本，手动检查后显示已是最新', async () => {
    render(<AboutPanel />)

    await waitFor(() => expect(screen.getByText('v0.2.0')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: '检查更新' }))

    await waitFor(() => expect(checkForUpdates).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByText('已是最新版本')).toBeTruthy())
  })

  it('Web 形态显示不支持提示且不渲染检查按钮', async () => {
    vi.mocked(isUpdateSupported).mockReturnValueOnce(false)
    render(<AboutPanel />)

    expect(await screen.findByText('Web 形态不支持自动更新；请使用桌面端。')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '检查更新' })).toBeNull()
  })

  it('发现新版本时展示版本/大小并提供下载', async () => {
    vi.mocked(getUpdateState).mockResolvedValueOnce({
      phase: 'available',
      currentVersion: '0.2.0',
      supported: true,
      availableVersion: '0.3.0',
      sizeBytes: 153597724,
    })
    render(<AboutPanel />)

    expect(await screen.findByText('发现新版本 v0.3.0 · 更新包约 146 MB')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '下载更新' }))

    await waitFor(() => expect(downloadUpdate).toHaveBeenCalledTimes(1))
  })

  it('展开更新日志时拉取并渲染版本、日期与分节', async () => {
    render(<AboutPanel />)

    fireEvent.click(screen.getByRole('button', { name: '查看更新日志' }))

    await waitFor(() => expect(getChangelog).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('v0.3.0')).toBeTruthy()
    expect(screen.getByText('2026-11-27')).toBeTruthy()
    expect(screen.getByText('新功能')).toBeTruthy()
    expect(screen.getByText('desktop: 接入 Windows 自动更新')).toBeTruthy()
  })

  it('更新日志取不到时降级为提示文案，面板其余部分照常', async () => {
    vi.mocked(getChangelog).mockResolvedValueOnce({ ok: false, error: 'unavailable' })
    render(<AboutPanel />)

    fireEvent.click(screen.getByRole('button', { name: '查看更新日志' }))

    expect(
      await screen.findByText('暂时获取不到更新日志；可用下方链接在浏览器中查看。'),
    ).toBeTruthy()
    // 外链兜底仍在
    expect(screen.getByRole('link', { name: '查看版本说明' })).toBeTruthy()
  })

  it('Web 形态不渲染更新日志入口', async () => {
    vi.mocked(isUpdateSupported).mockReturnValueOnce(false)
    render(<AboutPanel />)

    expect(await screen.findByText('Web 形态不支持自动更新；请使用桌面端。')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '查看更新日志' })).toBeNull()
    expect(getChangelog).not.toHaveBeenCalled()
  })
})
