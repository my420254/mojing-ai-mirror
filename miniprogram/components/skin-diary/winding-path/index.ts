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
      const arrowPositions = displaySteps.slice(0, -1).map((_, i) => ({
        left: (posTable[i].left + posTable[i + 1].left) / 2,
        top: (posTable[i].top + posTable[i + 1].top) / 2,
      }))
      // 皇冠跟随最后一个步骤节点，居中在卡片上方
      const lastPos = posTable[list.length - 1] ?? posTable[posTable.length - 1]
      const crownLeft = lastPos.left + 20  // 卡片约 40% 宽，+20 近似居中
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
