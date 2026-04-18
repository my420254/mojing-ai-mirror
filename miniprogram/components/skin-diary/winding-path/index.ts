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
  },

  observers: {
    'steps, activeTab'(steps: StepVO[]) {
      const list = Array.isArray(steps) ? steps.slice(0, 3) : []
      const posTable: Array<{ left: number; top: number }> =
        list.length >= 3
          ? POS_3STEP.map((p) => ({ ...p }))
          : POS_2STEP.map((p) => ({ ...p }))

      // step1/step2 上移
      if (posTable[0]) posTable[0].top = 2
      if (posTable[1]) posTable[1].top = 28

      let crownLeft: number
      let crownTop: number

      if (list.length >= 3) {
        // step3 固定右下区域，不跟皇冠绑定
        posTable[2] = { left: 52, top: 40 }
        // 皇冠独立放在 step3 右下角外侧
        crownLeft = 82
        crownTop = 82
      } else {
        const lastPos = posTable[list.length - 1] ?? posTable[posTable.length - 1]
        crownLeft = lastPos.left + 34
        crownTop = lastPos.top - 8
      }

      const displaySteps: DisplayStep[] = list.map((s, i) => {
        const pos = posTable[i] ?? posTable[posTable.length - 1]
        return {
          ...s,
          _posLeft: pos.left,
          _posTop: pos.top,
        }
      })

      this.setData({
        displaySteps,
        showCrown: list.length > 0,
        crownLeft,
        crownTop,
      })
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

