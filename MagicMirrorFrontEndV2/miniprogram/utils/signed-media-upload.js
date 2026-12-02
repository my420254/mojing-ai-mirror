'use strict'

function normalizeUploadHeaders(rawHeader) {
  const out = {}
  if (rawHeader && typeof rawHeader === 'object') {
    for (const [k, v] of Object.entries(rawHeader)) {
      if (String(k).toLowerCase() === 'x-trace-id') continue
      out[k] = v
    }
  }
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

module.exports = {
  normalizeUploadHeaders,
  uploadLocalFileToApi,
}
