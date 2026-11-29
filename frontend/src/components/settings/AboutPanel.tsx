import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import {
  checkForUpdates,
  dismissUpdate,
  downloadUpdate,
  getChangelog,
  getUpdateState,
  installUpdate,
  isUpdateSupported,
  subscribeUpdateState,
  type ChangelogVersion,
  type UpdateState,
} from '../../api/desktopUpdate'
import { errorMessage } from './errorMessage'
import settingsStyles from './settings.module.css'
import aboutStyles from './AboutPanel.module.css'
import { makeS } from '../../utils/css'

const s = makeS(settingsStyles)
const a = makeS(aboutStyles)

const RELEASES_URL = 'https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/releases'

/** 已知分节 kind → i18n 键；未知 kind 原样展示，避免 release-please 新增类型时丢内容。 */
const CHANGELOG_SECTION_KINDS = ['feat', 'fix', 'perf', 'refactor', 'breaking'] as const

function formatSize(bytes: number | undefined): string {
  if (bytes === undefined || !Number.isFinite(bytes) || bytes <= 0) return ''
  const mb = bytes / (1024 * 1024)
  return `${mb >= 100 ? Math.round(mb) : mb.toFixed(1)} MB`
}

/** 设置中心 · 关于与更新（2026-11-27）：版本、检查/下载/安装与进度。 */
export function AboutPanel(): ReactNode {
  const { t } = useTranslation()
  const supported = isUpdateSupported()
  const [state, setState] = useState<UpdateState | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  const [changelogOpen, setChangelogOpen] = useState(false)
  const [changelog, setChangelog] = useState<ChangelogVersion[] | null>(null)
  const [changelogLoading, setChangelogLoading] = useState(false)
  const [changelogFailed, setChangelogFailed] = useState(false)
  // 只请求一次：折叠再展开不该重复打镜像链（主进程另有 30 分钟缓存，这里再挡一层）。
  const changelogRequested = useRef(false)

  useEffect(() => {
    if (!supported) return
    let cancelled = false
    getUpdateState()
      .then((next) => {
        if (!cancelled && next !== null) setState(next)
      })
      .catch((error: unknown) => {
        if (!cancelled) setActionError(errorMessage(error, t('settings.about.action_failed')))
      })
    const unsubscribe = subscribeUpdateState((next) => setState(next))
    return () => {
      cancelled = true
      unsubscribe()
    }
  }, [supported, t])

  // 更新日志（2026-11-29）：仅桌面端、仅展开时拉取；失败不阻断面板其余功能。
  useEffect(() => {
    if (!changelogOpen || !supported || changelogRequested.current) return
    changelogRequested.current = true
    let cancelled = false
    setChangelogLoading(true)
    setChangelogFailed(false)
    getChangelog()
      .then((result) => {
        if (cancelled) return
        if (result !== null && result.ok) setChangelog(result.payload.versions)
        else setChangelogFailed(true)
      })
      .catch(() => {
        if (!cancelled) setChangelogFailed(true)
      })
      .finally(() => {
        if (!cancelled) setChangelogLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [changelogOpen, supported])

  const run = (action: () => Promise<UpdateState | null>): void => {
    if (busy) return
    setBusy(true)
    setActionError('')
    void action()
      .then((next) => {
        if (next !== null) setState(next)
      })
      .catch((error: unknown) =>
        setActionError(errorMessage(error, t('settings.about.action_failed'))),
      )
      .finally(() => setBusy(false))
  }

  const phase = state?.phase ?? 'idle'
  const runtimeSupported = supported && (state?.supported ?? true)
  const locked = busy || phase === 'checking' || phase === 'downloading' || phase === 'installing'
  const percent = Math.max(0, Math.min(100, Math.round(state?.progressPercent ?? 0)))
  const size = formatSize(state?.sizeBytes)
  const errorText = actionError !== '' ? actionError : (state?.error ?? '')

  let statusText = t('settings.about.idle')
  if (phase === 'checking') statusText = t('settings.about.checking')
  else if (phase === 'up-to-date') statusText = t('settings.about.up_to_date')
  else if (phase === 'available') {
    statusText = `${t('settings.about.available', { version: state?.availableVersion ?? '' })}${
      size === '' ? '' : ` · ${t('settings.about.size', { size })}`
    }`
  } else if (phase === 'downloading') {
    statusText = t('settings.about.downloading', { percent })
  } else if (phase === 'downloaded') {
    statusText = t('settings.about.downloaded', { version: state?.availableVersion ?? '' })
  } else if (phase === 'installing') statusText = t('settings.about.installing')
  else if (phase === 'error') statusText = t('settings.about.failed')

  return (
    <section className={s('settings-panel')} aria-label={t('settings.about.title')}>
      <h3 className={s('settings-panel__title')}>{t('settings.about.title')}</h3>
      <p className={s('settings-panel__desc')}>{t('settings.about.desc')}</p>

      <div className={s('settings-field')}>
        <span className={s('settings-label')}>{t('settings.about.current_version')}</span>
        <span className={s('settings-hint')}>v{state?.currentVersion ?? '—'}</span>
      </div>

      {!supported ? (
        <p className={s('settings-hint')}>{t('settings.about.unsupported')}</p>
      ) : !runtimeSupported ? (
        <p className={s('settings-hint')}>{t('settings.about.windows_only')}</p>
      ) : (
        <>
          <p className={s('settings-status')} aria-live="polite">
            {statusText}
          </p>

          {phase === 'downloading' ? (
            <div
              className={a('about-progress')}
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent}
            >
              <div className={a('about-progress__bar')} style={{ width: `${percent}%` }} />
            </div>
          ) : null}

          <div className={s('settings-actions')}>
            {phase === 'available' ? (
              <>
                <button
                  type="button"
                  className={s('settings-btn settings-btn--primary')}
                  disabled={locked}
                  onClick={() => run(downloadUpdate)}
                >
                  {t('settings.about.download')}
                </button>
                <button
                  type="button"
                  className={s('settings-btn')}
                  disabled={locked}
                  onClick={() => run(dismissUpdate)}
                >
                  {t('settings.about.later')}
                </button>
              </>
            ) : null}

            {phase === 'downloaded' ? (
              <>
                <button
                  type="button"
                  className={s('settings-btn settings-btn--primary')}
                  disabled={locked}
                  onClick={() => run(installUpdate)}
                >
                  {t('settings.about.install')}
                </button>
                <button
                  type="button"
                  className={s('settings-btn')}
                  disabled={locked}
                  onClick={() => run(dismissUpdate)}
                >
                  {t('settings.about.later')}
                </button>
              </>
            ) : null}

            {phase !== 'available' && phase !== 'downloaded' ? (
              <button
                type="button"
                className={s('settings-btn settings-btn--primary')}
                disabled={locked}
                onClick={() => run(checkForUpdates)}
              >
                {phase === 'checking' ? t('settings.about.checking') : t('settings.about.check')}
              </button>
            ) : null}
          </div>
        </>
      )}

      {errorText !== '' ? (
        <p className={s('settings-status settings-status--error')}>{errorText}</p>
      ) : null}

      {supported ? (
        <div className={a('about-changelog')}>
          <button
            type="button"
            className={s('settings-btn')}
            aria-expanded={changelogOpen}
            onClick={() => setChangelogOpen((open) => !open)}
          >
            {t(changelogOpen ? 'settings.changelog.hide' : 'settings.changelog.show')}
          </button>

          {changelogOpen ? (
            <div className={a('about-changelog__body')} aria-live="polite">
              {changelogLoading ? (
                <p className={s('settings-hint')}>{t('settings.changelog.loading')}</p>
              ) : null}

              {changelogFailed ? (
                <p className={s('settings-hint')}>{t('settings.changelog.unavailable')}</p>
              ) : null}

              {changelog !== null
                ? changelog.map((entry) => (
                    <article className={a('about-changelog__entry')} key={entry.version}>
                      <header className={a('about-changelog__head')}>
                        <b>v{entry.version}</b>
                        {entry.date !== '' ? <span>{entry.date}</span> : null}
                      </header>
                      {entry.sections.map((section) => (
                        <div className={a('about-changelog__section')} key={section.kind}>
                          <h4>
                            {(CHANGELOG_SECTION_KINDS as readonly string[]).includes(section.kind)
                              ? t(`settings.changelog.section.${section.kind}`)
                              : section.kind}
                          </h4>
                          <ul>
                            {section.items.map((item) => (
                              <li key={item}>{item}</li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </article>
                  ))
                : null}
            </div>
          ) : null}
        </div>
      ) : null}

      <p className={s('settings-note')}>
        <a href={RELEASES_URL} target="_blank" rel="noopener noreferrer">
          {t('settings.about.release_notes')}
        </a>
      </p>
    </section>
  )
}
