import { z } from 'zod'

const Rec = z.record(z.string(), z.unknown())

export const EvalListSchema = z.object({
  items: z.array(Rec),
  schema_version: z.number().default(1),
})

export const EvalDatasetDetailSchema = z.object({
  dataset: Rec,
  cases: z.array(Rec),
  schema_version: z.number().default(1),
})

export const EvalRunResponseSchema = z.object({
  run: Rec,
  schema_version: z.number().default(1),
})

export const EvalRunResultsSchema = z.object({
  items: z.array(Rec),
  verdicts: z.array(Rec),
  annotations: z.array(Rec),
  schema_version: z.number().default(1),
})

export const EvalCompareSchema = z.object({
  left: Rec,
  right: Rec,
  config_diff: z.array(Rec),
  metrics: Rec,
  cases: z.array(Rec),
  summary: Rec,
  schema_version: z.number().default(1),
})

export const EvalJudgeSchema = z.object({
  status: z.string(),
  judge_version: z.string(),
  model: z.string().default(''),
  rubric_id: z.string().default('plan_quality'),
  schema_version: z.number().default(1),
})

export const EvalAnnotateNextSchema = z.object({
  done: z.boolean(),
  run_id: z.string().optional(),
  case_id: z.string().optional(),
  sentence: z.string().optional(),
  output: Rec.optional(),
  remaining: z.number().default(0),
  schema_version: z.number().default(1),
})

export const EvalAnnotationResponseSchema = z.object({
  annotation: Rec,
  remaining: z.number().default(0),
  schema_version: z.number().default(1),
})

export const EvalCalibrationListSchema = z.object({
  items: z.array(Rec),
  schema_version: z.number().default(1),
})

export type EvalListItem = z.infer<typeof EvalListSchema>['items'][number]
export type EvalCompareResult = z.infer<typeof EvalCompareSchema>
export type EvalAnnotateNext = z.infer<typeof EvalAnnotateNextSchema>
