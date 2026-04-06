// Pentagon max radius as % of the square container (calibrated against Figma)
const MAX_R = 35
const LEVELS = 5
const CX = 50
const CY = 50

Component({
  options: {
    addGlobalClass: true,
  },

  properties: {
    dimensions: {
      type: Array,
      value: [],
      observer: '_computeChartData',
    },
  },

  data: {
    bgLevels: [],
    dataPolygon: '',
    dataDots: [],
    axisLines: [],
  },

  lifetimes: {
    attached() {
      if (this.data.dimensions && this.data.dimensions.length) {
        this._computeChartData()
      }
    },
  },

  methods: {
    _computeChartData() {
      const dims = this.data.dimensions
      if (!dims || dims.length === 0) return

      const n = dims.length
      // Angles clockwise from top: -90°, -18°, 54°, 126°, 198°
      const angles = Array.from({ length: n }, (_, i) =>
        (2 * Math.PI * i / n) - Math.PI / 2
      )

      // Convert value to percentage string
      const pct = (v) => v.toFixed(2) + '%'
      // Compute vertex position as "X% Y%" string
      const vert = (r, ai) =>
        `${pct(CX + r * Math.cos(angles[ai]))} ${pct(CY + r * Math.sin(angles[ai]))}`

      // Background pentagon levels (drawn outer→inner so inner is darker)
      const bgLevels = Array.from({ length: LEVELS }, (_, idx) => {
        const lv = LEVELS - idx   // 5, 4, 3, 2, 1
        const r = MAX_R * lv / LEVELS
        const pts = Array.from({ length: n }, (_, i) => vert(r, i)).join(', ')
        return { clipPath: `polygon(${pts})`, bg: `rgba(212,176,106,0.07)` }
      })

      // Data polygon
      const dataPts = dims.map((dim, i) =>
        vert(MAX_R * ((dim.score || 0) / 100), i)
      ).join(', ')
      const dataPolygon = `polygon(${dataPts})`

      // Data dots (centered at vertex via transform: translate(-50%,-50%))
      const dataDots = dims.map((dim, i) => {
        const r = MAX_R * ((dim.score || 0) / 100)
        return {
          left: pct(CX + r * Math.cos(angles[i])),
          top:  pct(CY + r * Math.sin(angles[i])),
          statusType: dim.statusType,
        }
      })

      // Axis lines: rotate from center, width = MAX_R% of container
      const axisLines = angles.map(angle => ({
        deg: (angle * 180 / Math.PI).toFixed(1),
      }))

      this.setData({ bgLevels, dataPolygon, dataDots, axisLines })
    },
  },
})
