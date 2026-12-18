import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getEvalNextAnnotation, getEvalRuns, postEvalAnnotation } from '../../api/endpoints'
import type { EvalAnnotateNext } from '../../schemas/eval'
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

export function BlindAnnotate() {
  const { t } = useTranslation()
  const [runs, setRuns] = useState<Record<string, unknown>[]>([])
  const [runId, setRunId] = useState('')
  const [current, setCurrent] = useState<EvalAnnotateNext | null>(null)
  const [note, setNote] = useState('')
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

  const loadNext = async (targetRun: string): Promise<void> => {
    if (targetRun === '') return
    setError('')
    try {
      setCurrent(await getEvalNextAnnotation(targetRun))
      setNote('')
    } catch (err) {
      setError(errorMessage(err, t('evals.load_failed')))
    }
  }

  const submit = async (label: 'pass' | 'fail' | 'skip'): Promise<void> => {
    if (current === null || current.done || !current.case_id) return
    setError('')
    try {
      const data = await postEvalAnnotation({
        run_id: runId,
        case_id: current.case_id,
        label,
        note,
        annotator: 'local',
      })
      const next = await getEvalNextAnnotation(runId)
      setCurrent({ ...next, remaining: data.remaining })
      setNote('')
    } catch (err) {
      setError(errorMessage(err, t('evals.save_failed')))
    }
  }

  const output = current?.output ?? {}
  const changes = Array.isArray(output.changes) ? output.changes.map((item) => text(item)) : []

  return (
    <div className={s('eval-body')}>
      <div className={s('eval-row')}>
        <select
          className={s('eval-input')}
          aria-label={t('evals.run')}
          value={runId}
          onChange={(event) => {
            const next = event.currentTarget.value
            setRunId(next)
            setCurrent(null)
            void loadNext(next)
          }}
        >
          <option value="">{t('evals.run')}</option>
          {runs.map((run) => (
            <option key={text(run.run_id)} value={text(run.run_id)}>
              {text(run.run_id).slice(0, 8)} · {text(run.dataset_id)}
            </option>
          ))}
        </select>
        <button type="button" className={s('eval-button')} onClick={() => void loadNext(runId)}>
          {t('evals.refresh')}
        </button>
      </div>
      <p className={s('eval-muted')}>{t('evals.blind_hint')}</p>
      {error !== '' ? <p className={s('eval-error')}>{error}</p> : null}
      {current === null ? null : current.done ? (
        <p className={s('eval-status')}>{t('evals.annotate_done')}</p>
      ) : (
        <div className={s('eval-stack')}>
          <p className={s('eval-muted')}>
            {t('evals.remaining')}: {current.remaining} · {t('evals.case_id')}: {current.case_id}
          </p>
          <h4>{t('evals.sentence')}</h4>
          <p>{current.sentence}</p>
          <h4>{t('evals.output')}</h4>
          {text(output.title) !== '' ? <p>{text(output.title)}</p> : null}
          <pre className={s('eval-pre')}>{text(output.body) || text(output.reply_text)}</pre>
          {changes.length > 0 ? (
            <ul>
              {changes.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
          ) : null}
          <label className={s('eval-field')}>
            <span>{t('evals.note')}</span>
            <input
              className={s('eval-input')}
              value={note}
              onChange={(event) => setNote(event.currentTarget.value)}
            />
          </label>
          <div className={s('eval-row')}>
            <button type="button" className={s('eval-button')} onClick={() => void submit('pass')}>
              {t('evals.pass')}
            </button>
            <button type="button" className={s('eval-button')} onClick={() => void submit('fail')}>
              {t('evals.fail')}
            </button>
            <button type="button" className={s('eval-button')} onClick={() => void submit('skip')}>
              {t('evals.skip')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
