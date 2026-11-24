'use strict'

const VALID_TRACE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/
let uploadTraceSeq = 0

function makeFallbackTraceId() {
  const cryptoObj = typeof globalThis !== 'undefined' ? globalThis.crypto : undefined
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    const id = cryptoObj.randomUUID()
    if (VALID_TRACE_ID_RE.test(id)) return id
  }
  uploadTraceSeq = (uploadTraceSeq + 1) & 0xffff
  const ts = Date.now().toString(16)
  const rand = Math.random().toString(16).slice(2, 14).padEnd(12, '0')
  const seq = uploadTraceSeq.toString(16).padStart(4, '0')
  return `mp-up-${ts}-${seq}-${rand}`
}

function normalizeUploadHeaders(rawHeader) {
  const out = {}
  let traceId = ''
  if (rawHeader && typeof rawHeader === 'object') {
    for (const [k, v] of Object.entries(rawHeader)) {
      if (String(k).toLowerCase() === 'x-trace-id') {
        if (!traceId && typeof v === 'string' && VALID_TRACE_ID_RE.test(v.trim())) {
          traceId = v.trim()
        }
        continue
      }
      out[k] = v
    }
  }
  out['X-Trace-Id'] = traceId || makeFallbackTraceId()
  return out
}

function uploadLocalFileToApi(options) {
  const { wxApi, filePath, url, header, formData } = options
  if (!filePath || !url) return Promise.reject(new Error('图片上传参数不完整'))
  return new Promise((resolve, reject) => {
    wxApi.uploadFile({
      url,
      filePath,
      name: 'file',
      header: normalizeUploadHeaders(header),
      formData: formData || {},
      timeout: 60000,
      success: (response) => {
        const statusCode = Number(response && response.statusCode)
        if (statusCode < 200 || statusCode >= 300) {
          reject(new Error(`图片上传失败（HTTP ${statusCode || 'unknown'}）`))
          return
        }
        try {
          const parsed = typeof response.data === 'string' ? JSON.parse(response.data) : response.data
          if (
            parsed &&
            typeof parsed === 'object' &&
            !Array.isArray(parsed) &&
            parsed.msg === undefined &&
            typeof parsed.message === 'string'
          ) {
            resolve({ ...parsed, msg: parsed.message })
            return
          }
          resolve(parsed)
        } catch (_parseErr) {
          reject(new Error('图片上传响应不是有效 JSON'))
        }
      },
      fail: reject,
    })
  })
}

module.exports = { uploadLocalFileToApi }
