import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { createEvalRun, getEvalDatasets } from '../../api/endpoints'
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

export function DatasetList() {
  const { t } = useTranslation()
  const [items, setItems] = useState<Record<string, unknown>[]>([])
  const [modelId, setModelId] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')

  const load = async (): Promise<void> => {
    setError('')
    try {
      const data = await getEvalDatasets()
      setItems(data.items ?? [])
    } catch (err) {
      setError(errorMessage(err, t('evals.load_failed')))
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const start = async (datasetId: string): Promise<void> => {
    setBusy(true)
    setStatus('')
    setError('')
    try {
      const data = await createEvalRun({
        dataset_id: datasetId,
        mode: 'replay',
        arm: { model_id: modelId.trim() },
        judge: false,
      })
      setStatus(`${t('evals.run')}: ${text(data.run.run_id).slice(0, 8)}`)
    } catch (err) {
      setError(errorMessage(err, t('evals.save_failed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={s('eval-body')}>
      <div className={s('eval-row')}>
        <label className={s('eval-field')}>
          <span>{t('evals.model_id')}</span>
          <input
            className={s('eval-input')}
            value={modelId}
            onChange={(event) => setModelId(event.currentTarget.value)}
            placeholder="qwen2.5:14b"
          />
        </label>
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
              <th>{t('evals.dataset')}</th>
              <th>kind</th>
              <th>{t('evals.case_count')}</th>
              <th>version</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const id = text(item.dataset_id)
              return (
                <tr key={id}>
                  <td>{id}</td>
                  <td>{text(item.kind)}</td>
                  <td>{text(item.case_count)}</td>
                  <td>{text(item.version)}</td>
                  <td>
                    <button
                      type="button"
                      className={s('eval-button')}
                      disabled={busy || modelId.trim() === ''}
                      onClick={() => void start(id)}
                    >
                      {t('evals.start_run')}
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
