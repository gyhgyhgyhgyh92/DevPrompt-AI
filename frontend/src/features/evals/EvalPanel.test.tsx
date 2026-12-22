import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import '../../i18n'
import { EvalPanel } from './EvalPanel'

vi.mock('../../api/endpoints', () => ({
  getEvalDatasets: vi.fn(async () => ({ items: [], schema_version: 1 })),
  getEvalRuns: vi.fn(async () => ({ items: [], schema_version: 1 })),
  getEvalCalibrations: vi.fn(async () => ({ items: [], schema_version: 1 })),
  postEvalCalibration: vi.fn(async () => ({ items: [], schema_version: 1 })),
  getEvalNextAnnotation: vi.fn(async () => ({
    done: true,
    remaining: 0,
    schema_version: 1,
  })),
  createEvalRun: vi.fn(),
  compareEvalRuns: vi.fn(),
  postEvalJudge: vi.fn(),
  postEvalAnnotation: vi.fn(),
}))

describe('EvalPanel', () => {
  it('renders tabs and switches to calibration view', async () => {
    const user = userEvent.setup()
    render(<EvalPanel />)
    expect(screen.getByRole('tab', { name: '任务集' }).getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByText('暂无数据')).toBeTruthy()
    await user.click(screen.getByRole('tab', { name: '校准' }))
    expect(screen.getByRole('tab', { name: '校准' }).getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByText('暂无数据')).toBeTruthy()
  })
})
