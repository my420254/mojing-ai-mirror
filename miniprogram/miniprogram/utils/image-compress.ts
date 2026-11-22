export const DEFAULT_IMAGE_MAX_BYTES = 500 * 1024
export const DEFAULT_IMAGE_COMPRESS_QUALITIES: readonly number[] = [80, 65, 50, 35]

export function getLocalFileSizeBytes(filePath: string): Promise<number> {
  return new Promise((resolve) => {
    try {
      wx.getFileSystemManager().getFileInfo({
        filePath,
        success: (r) => resolve(typeof r.size === 'number' ? r.size : 0),
        fail: () => resolve(0),
      })
    } catch {
      resolve(0)
    }
  })
}

export function compressImageOnce(src: string, quality: number): Promise<string> {
  return new Promise((resolve) => {
    wx.compressImage({
      src,
      quality,
      success: (res) => resolve(res.tempFilePath || src),
      fail: () => resolve(src),
    })
  })
}

/**
 * 逐级降质压缩图片至目标大小以内（默认 500KB）。
 */
export async function compressImageToTarget(
  src: string,
  maxBytes: number = DEFAULT_IMAGE_MAX_BYTES,
  qualities: readonly number[] = DEFAULT_IMAGE_COMPRESS_QUALITIES,
): Promise<string> {
  let path = src
  for (let i = 0; i < qualities.length; i++) {
    path = await compressImageOnce(path, qualities[i])
    const bytes = await getLocalFileSizeBytes(path)
    if (bytes === 0 || bytes <= maxBytes) {
      break
    }
  }
  return path
}
