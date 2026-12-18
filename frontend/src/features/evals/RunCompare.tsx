import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { compareEvalRuns, getEvalRuns } from '../../api/endpoints'
import type { EvalCompareResult } from '../../schemas/eval'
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

function metricText(value: unknown): string {
  if (typeof value !== 'number') return '—'
  return Number.isInteger(value) ? String(value) : value.toFixed(3)
}

export function RunCompare() {
  const { t } = useTranslation()
  const [runs, setRuns] = useState<Record<string, unknown>[]>([])
  const [leftId, setLeftId] = useState('')
  const [rightId, setRightId] = useState('')
  const [report, setReport] = useState<EvalCompareResult | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    void (async () => {
      try {
        const data = await getEvalRuns({ limit: 50 })
        setRuns(data.items ?? [])
      } catch (err) {
        setError(errorMessage(err, t('evals.load_failed')))
      }
    })()
  }, [t])

  const compare = async (): Promise<void> => {
    if (leftId === '' || rightId === '') return
    setError('')
    try {
      setReport(await compareEvalRuns(leftId, rightId))
    } catch (err) {
      setError(errorMessage(err, t('evals.save_failed')))
    }
  }

  return (
    <div className={s('eval-body')}>
      <div className={s('eval-row')}>
        <select
          className={s('eval-input')}
          aria-label={t('evals.left_run')}
          value={leftId}
          onChange={(event) => setLeftId(event.currentTarget.value)}
        >
          <option value="">{t('evals.left_run')}</option>
          {runs.map((run) => (
            <option key={text(run.run_id)} value={text(run.run_id)}>
              {text(run.run_id).slice(0, 8)} · {text(run.dataset_id)} · {text(run.mode)}
            </option>
          ))}
        </select>
        <select
          className={s('eval-input')}
          aria-label={t('evals.right_run')}
          value={rightId}
          onChange={(event) => setRightId(event.currentTarget.value)}
        >
          <option value="">{t('evals.right_run')}</option>
          {runs.map((run) => (
            <option key={text(run.run_id)} value={text(run.run_id)}>
              {text(run.run_id).slice(0, 8)} · {text(run.dataset_id)} · {text(run.mode)}
            </option>
          ))}
        </select>
        <button type="button" className={s('eval-button')} onClick={() => void compare()}>
          {t('evals.compare_runs')}
        </button>
      </div>
      {error !== '' ? <p className={s('eval-error')}>{error}</p> : null}
      {report === null ? null : (
        <div className={s('eval-stack')}>
          <h4>{t('evals.config_diff')}</h4>
          {report.config_diff.length === 0 ? (
            <p className={s('eval-muted')}>{t('evals.no_diff')}</p>
          ) : (
            <table className={s('eval-table')}>
              <thead>
                <tr>
                  <th>{t('evals.field')}</th>
                  <th>{t('evals.left')}</th>
                  <th>{t('evals.right')}</th>
                </tr>
              </thead>
              <tbody>
                {report.config_diff.map((item, index) => (
                  <tr key={`${text(item.field)}-${index}`}>
                    <td>{text(item.field)}</td>
                    <td>{text(item.left)}</td>
                    <td>{text(item.right)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <h4>{t('evals.metrics_delta')}</h4>
          <table className={s('eval-table')}>
            <thead>
              <tr>
                <th>metric</th>
                <th>{t('evals.left')}</th>
                <th>{t('evals.right')}</th>
                <th>delta</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(report.metrics).map(([key, value]) => {
                const row = (value ?? {}) as Record<string, unknown>
                return (
                  <tr key={key}>
                    <td>{key}</td>
                    <td>{metricText(row.left)}</td>
                    <td>{metricText(row.right)}</td>
                    <td>{metricText(row.delta)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <h4>
            {t('evals.case_flips')} ({text(report.summary.improved ?? 0)}↑ /{' '}
            {text(report.summary.regressed ?? 0)}↓ / {text(report.summary.same ?? 0)}=)
          </h4>
          <table className={s('eval-table')}>
            <thead>
              <tr>
                <th>{t('evals.case_id')}</th>
                <th>{t('evals.left')}</th>
                <th>{t('evals.right')}</th>
                <th>change</th>
              </tr>
            </thead>
            <tbody>
              {report.cases.map((item) => (
                <tr key={text(item.case_id)}>
                  <td>{text(item.case_id)}</td>
                  <td>{text(item.left_passed)}</td>
                  <td>{text(item.right_passed)}</td>
                  <td>{text(item.change)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
