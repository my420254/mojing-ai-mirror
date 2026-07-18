export type ExternalTaskProgressKind = 'deep-report' | 'skin-diary' | 'skincare-cabinet'

const STAGE_TARGETS: Record<ExternalTaskProgressKind, Record<string, number>> = {
  'skin-diary': {
    task_created: 5,
    preparing: 15,
    diary_analysis: 25,
    model_input: 35,
    focus_summary: 45,
    routine_generation: 70,
    model_output: 85,
    content_finalize: 95,
  },
  'deep-report': {
    task_created: 5,
    image_analysis: 25,
    langgraph_attempt: 35,
    kimi_fallback: 35,
    profile_merge: 45,
    langgraph_completed: 70,
    kimi_fallback_completed: 70,
    deep_content: 75,
    result_parsed: 85,
    care_plan: 90,
    formatting: 94,
    writing_result: 95,
  },
  'skincare-cabinet': {
    accepted: 10,
    product_recognition: 45,
    postgres_content_writing: 85,
    backend_product_written: 85,
  },
}

const UNKNOWN_PROGRESS_TARGETS: Record<ExternalTaskProgressKind, number> = {
  'skin-diary': 15,
  'deep-report': 35,
  'skincare-cabinet': 10,
}

export function externalTaskProgressTarget(
  kind: ExternalTaskProgressKind,
  stageCode?: string,
  status?: string,
): number {
  const normalizedStatus = String(status || '').trim()
  if (normalizedStatus === 'completed') return 100
  if (normalizedStatus === 'failed' || normalizedStatus === 'cancelled') return 0
  if (normalizedStatus === 'requested') return 2
  if (normalizedStatus === 'accepted') return kind === 'skincare-cabinet' ? 10 : 5

  const normalizedStage = String(stageCode || '').trim()
  return STAGE_TARGETS[kind][normalizedStage] || UNKNOWN_PROGRESS_TARGETS[kind]
}
