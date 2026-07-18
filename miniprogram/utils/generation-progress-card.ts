export type GenerationProgressCardKind = 'deep-report' | 'skin-diary' | 'skincare-cabinet'

interface GenerationProgressCardPresentation {
  title: string
  interactive: boolean
}

const DEFAULT_TITLES: Record<GenerationProgressCardKind, string> = {
  'deep-report': '深度报告',
  'skin-diary': '肌肤日记',
  'skincare-cabinet': '护肤品识别',
}

export function getGenerationProgressCardPresentation(
  kind: GenerationProgressCardKind,
  rawTitle?: string,
): GenerationProgressCardPresentation {
  const title = String(rawTitle || '').trim()
  const isServiceTechnicalTitle =
    (kind === 'deep-report' && /^DeepResearch task$/i.test(title)) ||
    (kind === 'skincare-cabinet' && /^SkinVault task$/i.test(title))

  if (kind === 'skin-diary' || isServiceTechnicalTitle) {
    return { title: DEFAULT_TITLES[kind], interactive: true }
  }

  return {
    title: title || DEFAULT_TITLES[kind],
    interactive: true,
  }
}

export function resolveSkinDiaryDetailId(
  renderViewId?: string,
  contentId?: string,
): string {
  return String(renderViewId || '').trim() ||
    String(contentId || '').trim()
}

export function resolveDeepReportDetailId(
  renderViewId?: string,
  taskId?: string,
): string {
  return String(taskId || '').trim() ||
    String(renderViewId || '').trim()
}
