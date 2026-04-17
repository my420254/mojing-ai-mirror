// 最佳实践：百分比定位
// 容器用 padding-bottom: 121.7% 锁定 SVG 宽高比（392.328/322.401）
// 所有 overlay 坐标均以百分比表示，随容器自动等比缩放，彻底告别 rpx 硬编码错位
import type { StepVO } from '../../../api/skin-diary'
import { SKIN_DIARY_WINDING_PATH, SKIN_DIARY_CROWN_ICON } from '../../../constants/ui-assets'

// 3-step 百分比坐标（左上 corner 为原点，基于当前视觉对齐）
const POS_3STEP: Array<{ left: number; top: number }> = [
  { left: 50.0, top: 16.8 }, // step1 右上（左移防溢出）
  { left: 0,   top: 37.4 }, // step2 左中
  { left: 58, top: 74 }, // step3 底部右（避免遮住时间戳）
]

// 2-step 百分比坐标
const POS_2STEP: Array<{ left: number; top: number }> = [
  { left: 50.0, top: 16.8 }, // step1 右上（左移防溢出）
  { left: 0,   top: 37.4 }, // step2 左中
]

// 顺序箭头：精确落在 SVG Bezier 路径上
// viewBox 322.401×392.328，坐标转百分比 = coord/dim*100
// 3-step 箭头：seg2 t≈0.25 → (35%,34%)；seg3 t≈0.05 → (62%,55%)
const ARROW_3STEP: Array<{ left: number; top: number }> = [
  { left: 35, top: 34 }, // step1→step2：seg2 Bezier t=0.25
  { left: 62, top: 55 }, // step2→step3：seg3 Bezier t=0.05
]
// 2-step 箭头：仅 seg2 t≈0.25
const ARROW_2STEP: Array<{ left: number; top: number }> = [
  { left: 35, top: 34 },
]

interface DisplayStep extends StepVO {
  _posLeft: number
  _posTop: number
}

Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    steps: { type: Array, value: [] as StepVO[] },
    activeTab: { type: String, value: 'morning' as 'morning' | 'evening' },
  },

  data: {
    windingPathUrl: SKIN_DIARY_WINDING_PATH,
    crownUrl: SKIN_DIARY_CROWN_ICON,
    displaySteps: [] as DisplayStep[],
    showCrown: false,
    crownLeft: 70,
    crownTop: 60,
    arrowPositions: [] as Array<{ left: number; top: number }>,
  },

  observers: {
    'steps, activeTab'(steps: StepVO[]) {
      const list = Array.isArray(steps) ? steps.slice(0, 3) : []
      const posTable = list.length >= 3 ? POS_3STEP : POS_2STEP
      const displaySteps: DisplayStep[] = list.map((s, i) => {
        const pos = posTable[i] ?? posTable[posTable.length - 1]
        return { ...s, _posLeft: pos.left, _posTop: pos.top }
      })
      // 箭头落在 SVG Bezier 曲线精确坐标，而非步骤节点中点
      const arrowTable = list.length >= 3 ? ARROW_3STEP : ARROW_2STEP
      const arrowPositions = arrowTable.slice(0, list.length - 1)
      // 皇冠跟随最后一个步骤节点，居中在卡片上方
      const lastPos = posTable[list.length - 1] ?? posTable[posTable.length - 1]
      const crownLeft = lastPos.left + 28  // 卡片约 40% 宽，+28 近似右侧居中
      const crownTop = lastPos.top - 8    // 卡片顶部上方约 8%
      this.setData({ displaySteps, showCrown: list.length > 0, arrowPositions, crownLeft, crownTop })
    },
  },

  methods: {
    onSwitchLeft() {
      this.triggerEvent('tabswitch', { direction: 'left' })
    },

    onSwitchRight() {
      this.triggerEvent('tabswitch', { direction: 'right' })
    },

    onStepTap(e: WechatMiniprogram.CustomEvent<{ step: StepVO; index: number; activeTab: 'morning' | 'evening' }>) {
      this.triggerEvent('steptap', e.detail)
    },
  },
})
