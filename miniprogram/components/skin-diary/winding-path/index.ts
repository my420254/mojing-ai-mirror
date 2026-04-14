// Figma: node 104-266 winding-path 区域
// 使用 SKIN_DIARY_WINDING_PATH 背景图；step-node 坐标从 Figma 节点读取（rpx = px × 2）
// 3-步布局（Figma 104-266 三步形态）/ 2-步布局（Figma 107-1134 两步形态）
import type { StepVO } from '../../../api/skin-diary'
import { SKIN_DIARY_WINDING_PATH } from '../../../constants/ui-assets'

// 坐标单位：rpx（px × 2），相对卡片内部左上角
// 3-step 布局（Figma node 104-266 concern·morning：step1 top-left，step2 top-right，step3 bottom-right with focus）
const POS_3STEP: Array<{ left: number; top: number }> = [
  { left: -20, top: 80 },
  { left: 280, top: 26 },
  { left: 190, top: 540 },
]

// 2-step 布局（Figma node 107-1134 excellent·morning：step1 上右，step2 下左）
const POS_2STEP: Array<{ left: number; top: number }> = [
  { left: 340, top: 210 },
  { left: 190, top: 450 },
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
    displaySteps: [] as DisplayStep[],
  },

  observers: {
    steps(steps: StepVO[]) {
      const list = Array.isArray(steps) ? steps.slice(0, 3) : []
      const posTable = list.length >= 3 ? POS_3STEP : POS_2STEP
      const displaySteps: DisplayStep[] = list.map((s, i) => {
        const pos = posTable[i] ?? posTable[posTable.length - 1]
        return { ...s, _posLeft: pos.left, _posTop: pos.top }
      })
      this.setData({ displaySteps })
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
