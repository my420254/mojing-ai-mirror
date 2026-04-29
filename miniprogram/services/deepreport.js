/**
 * 深度报告接口服务（适配 ui/miniprogram/utils/request.ts）
 */

// request.ts 编译后 default export 通过 .default 访问
const request = require('../utils/request').default

/**
 * 获取最新报告（不限已读/未读，取列表第一条）
 */
function getLatestReport() {
  return request({ url: '/report/list', method: 'GET', params: { limit: 1 }, custom: { showLoading: false } })
    .then(function(res) {
      console.log('[deepreport] /report/list raw res:', JSON.stringify(res))
      var list = res.data
      return Array.isArray(list) && list.length > 0 ? list[0] : null
    })
}

/**
 * 获取报告详情
 * @param {string} reportId
 */
function getReport(reportId) {
  return request({ url: '/report/' + reportId, method: 'GET' })
    .then(function(res) { return res.data })
}

/**
 * 获取深度报告 overview markdown 详情（懒加载）
 * 后端从 mojing_deep_analysis_reports.overview_json 读取并切分参考文献后返回。
 * @param {string} reportId
 */
function getReportOverview(reportId) {
  return request({ url: '/report/' + reportId + '/overview', method: 'GET' })
    .then(function(res) { return res.data })
}

/**
 * 标记报告已读
 * @param {string} reportId
 */
function markRead(reportId) {
  return request({ url: '/report/' + reportId + '/read', method: 'PUT', custom: { showLoading: false, showError: false } })
    .then(function(res) { return res.data })
}

/**
 * 获取报告列表（历史深度报告页使用）
 * @param {number} limit
 */
function getReportList(limit) {
  return request({ url: '/report/list', method: 'GET', params: { limit: limit || 20 }, custom: { showLoading: false } })
    .then(function(res) { return Array.isArray(res.data) ? res.data : [] })
}

/**
 * 获取成长趋势折线图数据（含 dayNumber/isFirstReport 快照元信息）
 * @param {string} reportId 当前打开报告ID；不传则走兼容路径返回全量
 * @param {number} limit
 * @returns {Promise<{points: Array, dayNumber: number, isFirstReport: boolean, firstDeepReportTime: string}>}
 */
function getGrowthChart(reportId, limit) {
  var params = { limit: limit || 50 }
  if (reportId) params.reportId = reportId
  return request({ url: '/report/growth-chart', method: 'GET', params: params, custom: { showLoading: false } })
    .then(function(res) {
      var data = res.data || {}
      return {
        points: Array.isArray(data.points) ? data.points : [],
        dayNumber: typeof data.dayNumber === 'number' ? data.dayNumber : 1,
        isFirstReport: data.isFirstReport === true,
        firstDeepReportTime: data.firstDeepReportTime || '',
      }
    })
}

/**
 * 重新生成深度报告
 * @param {string} reportId  当前报告ID
 * @param {string[]} focusTags 用户关注重点标签
 */
function regenerateReport(reportId, focusTags) {
  return request({
    url: '/report/regenerate',
    method: 'POST',
    data: { reportId: reportId, focusTags: focusTags || [] },
    custom: { showLoading: false, showError: false },
  }).then(function(res) { return res.data })
}

module.exports = { getLatestReport, getReport, getReportOverview, markRead, getReportList, getGrowthChart, regenerateReport }
