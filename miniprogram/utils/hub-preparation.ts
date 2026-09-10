export interface PreparationMemory {
  skin?: boolean
  product?: boolean
  seen?: boolean
  finished?: boolean
}

/** Only confirmed business records count; cached milestones never regress. */
export function resolvePreparation(saved: PreparationMemory, skinRecord: boolean, productRecord: boolean, expanded?: boolean) {
  if (saved.finished) return null
  const skin = Boolean(saved.skin || skinRecord)
  const product = Boolean(saved.product || productRecord)
  const count = Number(skin) + Number(product)
  return { skin, product, count, expanded: count === 2 || (expanded ?? !saved.seen) }
}
