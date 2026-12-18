import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getEvalRuns, postEvalJudge } from '../../api/endpoints'
import { errorMessage } from '../../components/settings/errorMessage'
import { makeS } from '../../utils/css'
import styles from './evals.module.css'

const s = makeS(styles)

function text(value: unknown): string {
  return typeof value === 'string'
    ? value
    : value === undefined || value === null
      ? ''
      : String(value)
}

export function RunList() {
  const { t } = useTranslation()
  const [items, setItems] = useState<Record<string, unknown>[]>([])
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')

  const load = async (): Promise<void> => {
    setError('')
    try {
      const data = await getEvalRuns({ limit: 50 })
      setItems(data.items ?? [])
    } catch (err) {
      setError(errorMessage(err, t('evals.load_failed')))
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const judge = async (runId: string): Promise<void> => {
    setError('')
    setStatus('')
    try {
      const data = await postEvalJudge(runId, { rubric_id: 'plan_quality' })
      setStatus(`${t('evals.judge_scheduled')}: ${data.judge_version}`)
    } catch (err) {
      setError(errorMessage(err, t('evals.save_failed')))
    }
  }

  return (
    <div className={s('eval-body')}>
      <div className={s('eval-row')}>
        <button type="button" className={s('eval-button')} onClick={() => void load()}>
          {t('evals.refresh')}
        </button>
      </div>
      {error !== '' ? <p className={s('eval-error')}>{error}</p> : null}
      {status !== '' ? <p className={s('eval-status')}>{status}</p> : null}
      {items.length === 0 ? (
        <p className={s('eval-muted')}>{t('evals.empty')}</p>
      ) : (
        <table className={s('eval-table')}>
          <thead>
            <tr>
              <th>{t('evals.run')}</th>
              <th>{t('evals.dataset')}</th>
              <th>mode</th>
              <th>{t('evals.status')}</th>
              <th>{t('evals.pass_rate')}</th>
              <th>model</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const runId = text(item.run_id)
              const summary = (item.summary ?? {}) as Record<string, unknown>
              const config = (item.config ?? {}) as Record<string, unknown>
              const passRate =
                typeof summary.pass_rate === 'number'
                  ? `${Math.round(summary.pass_rate * 100)}%`
                  : '—'
              return (
                <tr key={runId}>
                  <td title={runId}>{runId.slice(0, 8)}</td>
                  <td>{text(item.dataset_id)}</td>
                  <td>{text(item.mode)}</td>
                  <td>{text(item.status)}</td>
                  <td>
                    {passRate} ({text(summary.passed ?? 0)}/{text(summary.cases ?? 0)})
                  </td>
                  <td>{text(config.model_id)}</td>
                  <td>
                    <button
                      type="button"
                      className={s('eval-button')}
                      onClick={() => void judge(runId)}
                    >
                      {t('evals.start_judge')}
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
