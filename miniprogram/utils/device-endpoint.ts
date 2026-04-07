/**
 * 扫码 / 配网里的设备 TCP 端点。
 * 部分二维码把 `192.168.10.1:9000` 写在 ip 字段，若原样传给 `wx.createTCPSocket().connect` 会报 invalid address（address 必须为纯 IP 或域名，不能带端口）。
 */

export function normalizeDeviceEndpoint(
  ip: string,
  port: number | string | undefined,
): { ip: string; port: number } {
  let host = String(ip ?? '').trim()
  let p = Number(port)

  if (!Number.isFinite(p) || p <= 0 || p > 65535) {
    p = 8888
  }

  // IPv4:port 写在同一字段
  const m = /^(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})$/.exec(host)
  if (m) {
    host = m[1]
    const fromHost = parseInt(m[2], 10)
    if (fromHost > 0 && fromHost < 65536) {
      p = fromHost
    }
  }

  return { ip: host, port: p }
}
