const STAR_CHARS = ['✦', '✧', '✦', '✧', '✦', '✧', '✦', '✧', '✦', '✧', '✦', '✧', '✦', '✧', '✦', '✧']

Component({
  options: {
    addGlobalClass: true,
    multipleSlots: false,
  },

  properties: {
    bgStyle: {
      type: String,
      value: '',
    },
  },

  data: {
    leftStars: STAR_CHARS,
    rightStars: STAR_CHARS,
  },
})
