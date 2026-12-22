import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getEvalCalibrations, getEvalRuns, postEvalCalibration } from '../../api/endpoints'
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

function ratio(value: unknown): string {
  if (typeof value !== 'number') return '—'
  return value.toFixed(3)
}

export function CalibrationReport() {
  const { t } = useTranslation()
  const [items, setItems] = useState<Record<string, unknown>[]>([])
  const [runs, setRuns] = useState<Record<string, unknown>[]>([])
  const [runId, setRunId] = useState('')
  const [error, setError] = useState('')

  const load = async (): Promise<void> => {
    setError('')
    try {
      const data = await getEvalCalibrations()
      setItems(data.items ?? [])
    } catch (err) {
      setError(errorMessage(err, t('evals.load_failed')))
    }
  }

  const loadRuns = async (): Promise<void> => {
    try {
      const data = await getEvalRuns({ limit: 50 })
      setRuns(data.items ?? [])
    } catch (err) {
      setError(errorMessage(err, t('evals.load_failed')))
    }
  }

  const compute = async (): Promise<void> => {
    if (runId === '') return
    setError('')
    try {
      const data = await postEvalCalibration({ run_id: runId })
      setItems(data.items ?? [])
    } catch (err) {
      setError(errorMessage(err, t('evals.save_failed')))
    }
  }

  useEffect(() => {
    void load()
    void loadRuns()
  }, [])

  return (
    <div className={s('eval-body')}>
      <div className={s('eval-row')}>
        <select
          className={s('eval-input')}
          aria-label={t('evals.run')}
          value={runId}
          onChange={(event) => setRunId(event.currentTarget.value)}
        >
          <option value="">{t('evals.run')}</option>
          {runs.map((run) => (
            <option key={text(run.run_id)} value={text(run.run_id)}>
              {text(run.run_id)}
            </option>
          ))}
        </select>
        <button
          type="button"
          className={s('eval-button')}
          disabled={runId === ''}
          onClick={() => void compute()}
        >
          {t('evals.calculate')}
        </button>
        <button type="button" className={s('eval-button')} onClick={() => void load()}>
          {t('evals.refresh')}
        </button>
      </div>
      {error !== '' ? <p className={s('eval-error')}>{error}</p> : null}
      {items.length === 0 ? (
        <p className={s('eval-muted')}>{t('evals.empty')}</p>
      ) : (
        <table className={s('eval-table')}>
          <thead>
            <tr>
              <th>{t('evals.judge_version')}</th>
              <th>{t('evals.status')}</th>
              <th>n</th>
              <th>{t('evals.agreement')}</th>
              <th>{t('evals.kappa')}</th>
              <th>{t('evals.precision')}</th>
              <th>{t('evals.recall')}</th>
              <th>{t('evals.specificity')}</th>
              <th>{t('evals.disagreements')}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const metrics = (item.metrics ?? {}) as Record<string, unknown>
              const disagreements = Array.isArray(metrics.disagreements)
                ? metrics.disagreements.map((value) => text(value)).join(', ')
                : ''
              return (
                <tr key={text(item.calibration_id)}>
                  <td title={text(item.judge_version)}>{text(item.judge_version)}</td>
                  <td>
                    {text(metrics.status) === 'ok'
                      ? t('evals.ok')
                      : text(metrics.status) === 'degenerate'
                        ? '样本退化（无方差）'
                        : t('evals.insufficient')}
                  </td>
                  <td>{text(metrics.sample_n ?? item.sample_n)}</td>
                  <td>{ratio(metrics.agreement)}</td>
                  <td>{ratio(metrics.kappa)}</td>
                  <td>{ratio(metrics.precision)}</td>
                  <td>{ratio(metrics.recall)}</td>
                  <td>{ratio(metrics.specificity)}</td>
                  <td>{disagreements}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}
