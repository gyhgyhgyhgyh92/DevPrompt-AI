import { z } from 'zod'

/** GET /memory 单条记忆（契约 MemoryItemPayload）。 */
export const MemoryItemSchema = z.object({
  memory_id: z.string(),
  text: z.string(),
  tags: z.array(z.string()),
  score: z.number(),
})

/** GET /memory 数据体（契约 MemoryListResponse；失效项已在后端剔除）。 */
export const MemoryListSchema = z.object({
  items: z.array(MemoryItemSchema),
  total: z.number(),
})

/** DELETE /memory 数据体（契约 MemoryForgetResponse；实际失效条数）。 */
export const MemoryForgetSchema = z.object({
  deleted: z.number(),
})
