import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { makeS } from '../../utils/css'
import { BlindAnnotate } from './BlindAnnotate'
import { CalibrationReport } from './CalibrationReport'
import { DatasetList } from './DatasetList'
import { RunCompare } from './RunCompare'
import { RunList } from './RunList'
import styles from './evals.module.css'

const s = makeS(styles)

type TabKey = 'datasets' | 'runs' | 'compare' | 'annotate' | 'calibration'
const TABS: TabKey[] = ['datasets', 'runs', 'compare', 'annotate', 'calibration']

export function EvalPanel() {
  const { t } = useTranslation()
  const [tab, setTab] = useState<TabKey>('datasets')
  return (
    <div className={s('eval-panel')}>
      <header className={s('eval-header')}>
        <div>
          <h4 className={s('eval-title')}>{t('evals.title')}</h4>
          <p className={s('eval-muted')}>{t('evals.subtitle')}</p>
        </div>
        <div className={s('eval-tabs')} role="tablist" aria-label={t('evals.title')}>
          {TABS.map((key) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={tab === key}
              className={s(tab === key ? 'eval-tab eval-tab--active' : 'eval-tab')}
              onClick={() => setTab(key)}
            >
              {t(`evals.tabs.${key}`)}
            </button>
          ))}
        </div>
      </header>
      {tab === 'datasets' ? <DatasetList /> : null}
      {tab === 'runs' ? <RunList /> : null}
      {tab === 'compare' ? <RunCompare /> : null}
      {tab === 'annotate' ? <BlindAnnotate /> : null}
      {tab === 'calibration' ? <CalibrationReport /> : null}
    </div>
  )
}
