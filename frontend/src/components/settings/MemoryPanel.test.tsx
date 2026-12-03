import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { deleteMemory, getMemories } from '../../api/endpoints'
import { MemoryPanel } from './MemoryPanel'

vi.mock('../../api/endpoints', () => ({
  getMemories: vi.fn(),
  deleteMemory: vi.fn(),
}))

beforeEach(() => {
  vi.mocked(getMemories).mockResolvedValue({
    items: [{ memory_id: 'm1', text: '项目统一用 pnpm', tags: ['note'], score: 0.4 }],
    total: 1,
  })
  vi.mocked(deleteMemory).mockResolvedValue(1)
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('MemoryPanel', () => {
  it('列出记忆并在删除后移除该行', async () => {
    render(<MemoryPanel />)
    expect(await screen.findByText('项目统一用 pnpm')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /失效该记忆/ }))

    await waitFor(() => expect(deleteMemory).toHaveBeenCalledWith('m1', ''))
    await waitFor(() => expect(screen.queryByText('项目统一用 pnpm')).toBeNull())
  })

  it('空列表显示空态', async () => {
    vi.mocked(getMemories).mockResolvedValue({ items: [], total: 0 })

    render(<MemoryPanel />)

    expect(await screen.findByText('没有可展示的记忆')).toBeTruthy()
  })

  it('按项目路径刷新时去掉首尾空白', async () => {
    render(<MemoryPanel />)
    await screen.findByText('项目统一用 pnpm')

    fireEvent.change(screen.getByLabelText('项目路径'), { target: { value: '  D:/repo  ' } })
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))

    await waitFor(() => expect(getMemories).toHaveBeenCalledWith('D:/repo'))
  })

  it('删除失败时保留该行并报错', async () => {
    vi.mocked(deleteMemory).mockRejectedValue(new Error('boom'))

    render(<MemoryPanel />)
    await screen.findByText('项目统一用 pnpm')

    fireEvent.click(screen.getByRole('button', { name: /失效该记忆/ }))

    expect(await screen.findByText('boom')).toBeTruthy()
    expect(screen.queryByText('项目统一用 pnpm')).not.toBeNull()
  })
})
