/**
 * 个人皮肤档案（Personal Facial RAG Knowledge Base）接口
 * 支持：
 * 1. 查看已自动入库的面部检测报告/深度报告/肌肤日记及用户手动上传的面部档案（PDF/DOCX/MD/TXT/JPG/PNG）
 * 2. 上传个人皮肤档案文件（斑贴过敏试验单、VISIA检测报告、护肤品成分表图片等）
 * 3. 查询解析入库状态与删除档案
 */
import request, { getAccessToken, HTTP_API_PATH, HTTP_BASE_URL } from '../utils/request'
import { ensureTraceIdHeader } from '../utils/trace-id'

export interface PersonalDocItem {
  doc_id: string
  doc_name: string
  source_type: string
  chunk_count: number
  updated_at?: string | null
}

export interface PersonalDocListData {
  tenant_key: string
  /** Go 网关 /api/mojing/personal-docs 返回字段名为 docs */
  docs?: PersonalDocItem[]
  /** Agent 直连 /agent/personal-docs 返回字段名为 documents */
  documents?: PersonalDocItem[]
}

/** 兼容网关(docs)与 Agent 直连(documents)两种字段名 */
export function pickPersonalDocs(data: PersonalDocListData | undefined | null): PersonalDocItem[] | null {
  if (!data) return null
  if (Array.isArray(data.docs)) return data.docs
  if (Array.isArray(data.documents)) return data.documents
  return null
}

export interface PersonalDocUploadData {
  doc_id: string
  doc_name: string
  status: string
  chunks?: number
  dedup_hit?: boolean
}

export interface PersonalDocStatusData {
  doc_id: string
  doc_name?: string
  status: string
  chunks?: number
  error?: string
}

export function listPersonalDocs() {
  return request<PersonalDocListData>({
    url: '/mojing/personal-docs',
    method: 'GET',
    custom: { showLoading: false, showError: false },
  })
}

export function getPersonalDocStatus(docId: string) {
  return request<PersonalDocStatusData>({
    url: `/mojing/personal-docs/${encodeURIComponent(docId)}/status`,
    method: 'GET',
    custom: { showLoading: false, showError: false },
  })
}

export function deletePersonalDoc(docId: string) {
  return request<{ doc_id: string; deleted_chunks: number }>({
    url: `/mojing/personal-docs/${encodeURIComponent(docId)}`,
    method: 'DELETE',
    custom: { showLoading: true, loadingMsg: '删除中...' },
  })
}

export function uploadPersonalDocFile(filePath: string, fileName?: string): Promise<PersonalDocUploadData> {
  return new Promise((resolve, reject) => {
    const token = getAccessToken()
    const uploadUrl = `${HTTP_BASE_URL.replace(/\/+$/, '')}${HTTP_API_PATH}/mojing/personal-docs/upload`
    const uploadHeaders = ensureTraceIdHeader(token ? { Authorization: `Bearer ${token}` } : {}).headers
    wx.uploadFile({
      url: uploadUrl,
      filePath,
      name: 'file',
      formData: fileName ? { filename: fileName } : {},
      header: uploadHeaders,
      timeout: 35000,
      success(res) {
        try {
          const parsed = JSON.parse(res.data || '{}')
          if (res.statusCode >= 200 && res.statusCode < 300 && parsed.code === 0 && parsed.data) {
            resolve(parsed.data as PersonalDocUploadData)
            return
          }
          reject(new Error(parsed.message || parsed.msg || `上传失败(${res.statusCode})`))
        } catch (err) {
          reject(err instanceof Error ? err : new Error('解析上传响应失败'))
        }
      },
      fail(err) {
        reject(new Error(err.errMsg || '网络上传失败'))
      },
    })
  })
}
