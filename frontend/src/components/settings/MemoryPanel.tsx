import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Trash2 } from 'lucide-react'
import { deleteMemory, getMemories } from '../../api/endpoints'
import type { MemoryItemPayload } from '../../api/types'
import { errorMessage } from './errorMessage'
import styles from './settings.module.css'
import { makeS } from '../../utils/css'

const s = makeS(styles)

/** 记忆管理面板（2026-12-03）：按项目路径列出长期记忆，支持逐条失效。 */
export function MemoryPanel() {
  const { t } = useTranslation()
  const [project, setProject] = useState('')
  const [items, setItems] = useState<MemoryItemPayload[]>([])
  const [isBusy, setIsBusy] = useState(false)
  const [status, setStatus] = useState<{ ok: boolean; text: string }>({ ok: true, text: '' })

  const load = useCallback(
    async (target: string) => {
      setIsBusy(true)
      setStatus({ ok: true, text: '' })
      try {
        const data = await getMemories(target.trim())
        setItems(data.items ?? [])
      } catch (error) {
        setStatus({ ok: false, text: errorMessage(error, t('settings.memory.load_failed')) })
      } finally {
        setIsBusy(false)
      }
    },
    [t],
  )

  // 打开面板先读全局桶：项目路径由用户填，不在设置层猜当前项目
  useEffect(() => {
    void load('')
  }, [load])

  const handleDelete = async (memoryId: string) => {
    setIsBusy(true)
    try {
      const deleted = await deleteMemory(memoryId, project.trim())
      if (deleted > 0) {
        setItems((prev) => prev.filter((item) => item.memory_id !== memoryId))
        setStatus({ ok: true, text: t('settings.memory.deleted') })
      } else {
        setStatus({ ok: false, text: t('settings.memory.delete_failed') })
      }
    } catch (error) {
      setStatus({ ok: false, text: errorMessage(error, t('settings.memory.delete_failed')) })
    } finally {
      setIsBusy(false)
    }
  }

  return (
    <section className={s('settings-panel')} aria-label={t('settings.memory.title')}>
      <h3 className={s('settings-panel__title')}>{t('settings.memory.title')}</h3>
      <p className={s('settings-panel__desc')}>{t('settings.memory.desc')}</p>
      <div className={s('settings-field')}>
        <label className={s('settings-label')} htmlFor="settings-memory-project">
          {t('settings.memory.project')}
        </label>
        <input
          id="settings-memory-project"
          className={s('settings-input')}
          value={project}
          placeholder={t('settings.memory.project_placeholder')}
          onChange={(event) => setProject(event.currentTarget.value)}
        />
        <span className={s('settings-hint')}>{t('settings.memory.project_hint')}</span>
      </div>
      <div className={s('settings-actions')}>
        <button
          type="button"
          className={s('settings-btn settings-btn--primary')}
          disabled={isBusy}
          onClick={() => void load(project)}
        >
          {t('settings.memory.refresh')}
        </button>
      </div>
      {items.length === 0 ? (
        <p className={s('settings-note')}>
          {isBusy ? t('settings.loading') : t('settings.memory.empty')}
        </p>
      ) : (
        <ul className={s('provider-model-list')}>
          {items.map((item) => (
            <li className={s('provider-model-list__item')} key={item.memory_id}>
              <span className={s('provider-model-list__name')} title={item.text}>
                {item.text}
              </span>
              <button
                type="button"
                className={s('settings-btn settings-btn--danger')}
                aria-label={`${t('settings.memory.delete')}：${item.text}`}
                disabled={isBusy}
                onClick={() => void handleDelete(item.memory_id)}
              >
                <Trash2 size={14} strokeWidth={1.5} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {status.text !== '' ? (
        <p
          className={s(
            status.ok
              ? 'settings-status settings-status--ok'
              : 'settings-status settings-status--error',
          )}
        >
          {status.text}
        </p>
      ) : null}
    </section>
  )
}
