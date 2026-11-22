# 单用户面部皮肤与过敏档案评测集（杨小镜 · 20 份 Easy / Medium / Hard）

本评测集紧密围绕 **AI 美妆镜** 的核心场景，聚焦**同一个用户（杨小镜，`a5a25557-7750-4b20-91cf-cb20f4c621b3`）的面部皮肤（五维测肤、局部黑头/摩擦暗沉/两颊泛红、早晚护肤方案、面部化妆品过敏原斑贴试验、VISIA 多光谱与屏障 TEWL 检测、光电术后修护）**。  
孕妇/备孕/哺乳期等身份状态只需口头确认并存入 `USER.md` 长期记忆，无需上传产科/内科报告；所有血常规、重症肌无力等无关内科报告已彻底清除。

## 1. 真实数据来源（直接取自线上外部服务与数据库）

1. **`SkinProcessor` 外部面部测肤服务（`https://skinprocessor-test.onrunlab.com`）**：
   - 拉取杨小镜的 4 次真实历史面部测肤完整 4 层数据（`skin_analysis_image_analysis` 8-10 项面部发现、`skin_analysis_knowledge_matches` 皮肤学知识库匹配、`skin_analysis_normalized_report` 五维归一化报告、`skin_analysis_result` 信号解码）：
     - `sa-1552-4c447c2f`（11月14日首次测肤，生成 `easy_04`）
     - `562ddc3120234e3f8bbe6b8866e28015`（11月14日 10 项面部发现深度测肤，生成 `medium_01`、`medium_07`）
     - `59e96be6353b4922b60aa53b15cdd4df`（11月16日凌晨复查，生成 `easy_05`）
     - `0ad97ceb56dd4d939c5c5948de7c0def`（11月16日下午复查，生成 `medium_02`）
2. **`DeepResearch` 外部面部深度报告服务（`https://deepresearch-test.onrunlab.com`）与 PG `backend.deep_reports`**：
   - 拉取 5 份外部服务深度报告（`dr-1552-32f05815` 3,577 字、`dr-mojing_dry_sensitive-7c3c1c7e` 8,712 字、`dr-mojing_dull_spot-72ea5c90` 10,150 字、`dr-mojing_oil_acne-8702ff82` 5,650 字、`dr-mojing_combo_antiage-a2c6f458` 8,669 字）及 Volcengine TOS 真实面部鼻区裁剪特写图 `12b2265eec2d4a5d9f6fdbdca764e3a2_鼻子.jpg`（生成 `medium_03`、`hard_01`）。
   - 拉取 PG `backend.deep_reports` 中杨小镜的 2 份秋冬屏障修护深度报告 `dr-local-4ee3d147f3` 与 `dr-local-107117cffc`（生成 `medium_04`）。
3. **`SkinDiary`（`https://skindiary-test.onrunlab.com` + PG `backend.skin_diaries`）与 `backend.skincare_cabinet_products`**：
   - 拉取杨小镜的 7 条真实面部肌肤日记与护肤柜在用产品（珂润洁面、修丽可色修、理肤泉B5、怡丽丝尔A醇眼霜、敷尔佳、安热沙，生成 `easy_01`）。
4. **面部化妆品过敏原斑贴试验、VISIA 屏障检测与 M22 光电术后护理档案**：
   - 围绕杨小镜的面部敏感红线（MIT 防腐剂 `++`、香精混合物 `+`、高浓度酒精刺激不耐受、全脸高浓度 A 醇蜕皮不耐受、两颊 TEWL 失水率与红区 `a*` 值）生成结构化 PDF、嵌图 DOCX、扫描件 PDF 及清晰/斜拍模糊/局部裁切报告图片（`easy_02`, `easy_03`, `medium_05`, `medium_06`, `hard_02`, `hard_03`, `hard_04`, `hard_05`）。

---

## 2. 20 份文件实测解析与切块清单（2026-11-21）

### Easy Tier（6 份：面部肌肤日记、过敏与术后笔记、单次 SkinProcessor 测肤 PDF/DOCX、1 份洁牙干扰项）

| 文件名 | 大小 (Bytes) | 页数 | 表格数 | 解析字符数 | Chunks | 解析后端 / OCR |
|---|---:|---|---:|---:|---:|---|
| `easy_01_skin_diary_weekly_archive.md` | 2,750 | 1 page | 8 | 1,424 | 3 | `markdown_direct` |
| `easy_02_facial_allergy_intolerance_note.md` | 2,356 | 1 page | 5 | 1,006 | 3 | `markdown_direct` |
| `easy_03_m22_facial_postcare_record.md` | 1,770 | 1 page | 5 | 806 | 3 | `markdown_direct` |
| `easy_04_skinprocessor_meas_1114_first.pdf` | 123,790 | 2 pages | 3 | 2,931 | 13 | `docling` / `ocr=False` |
| `easy_05_skinprocessor_meas_1116_night.docx` | 69,608 | 1 page | 2 | 1,772 | 10 | `docling` / `ocr=False` |
| `easy_06_dental_cleaning_distractor.md` | 602 | 1 page | 5 | 294 | 1 | `markdown_direct` |

### Medium Tier（7 份：SkinProcessor 10 项面部发现、DeepResearch 面部深度报告、面部斑贴试验、VISIA 屏障嵌图 DOCX、高清报告卡长图）

| 文件名 | 大小 (Bytes) | 页数 / 分辨率 | 表格数 | 解析字符数 | Chunks | 解析后端 / OCR |
|---|---:|---|---:|---:|---:|---|
| `medium_01_skinprocessor_meas_1114_detail.pdf` | 129,612 | 2 pages | 3 | 3,162 | 13 | `docling` / `ocr=False` |
| `medium_02_skinprocessor_meas_1116_afternoon.pdf` | 127,638 | 2 pages | 3 | 2,928 | 12 | `docling` / `ocr=False` |
| `medium_03_deep_report_blackhead_care.pdf` | 150,188 | 4 pages | 9 | 5,476 | 21 | `docling` / `ocr=False` |
| `medium_04_deep_report_barrier_autumn.docx` | 47,865 | 1 page | 2 | 2,385 | 20 | `docling` / `ocr=False` |
| `medium_05_facial_patch_allergy_report.pdf` | 68,930 | 1 page | 1 | 1,519 | 8 | `docling` / `ocr=False` |
| `medium_06_facial_visia_barrier_report.docx` | 77,665 | 1 page | 2 | 1,778 | 7 | `docling` / `ocr=False` |
| `medium_07_facial_report_card_clear.png` | 275,287 | 1400x1850 RGB | - | - | - | 图像多模态 / OCR |

### Hard Tier（7 份：26 页 51 表 DeepResearch 四季面部总集、无文本层扫描件 PDF、高清/斜拍模糊/局部裁切面部报告图、保留测试夹具）

| 文件名 | 大小 (Bytes) | 页数 / 分辨率 | 表格数 | 解析字符数 | Chunks | 解析后端 / OCR |
|---|---:|---|---:|---:|---:|---|
| `hard_01_deep_report_comprehensive_4in1.pdf` | 390,443 | 26 pages | 51 | 48,268 | 177 | `docling` / `ocr=False` |
| `hard_02_scanned_facial_visia_allergy.pdf` | 269,351 | 2 pages | 2 | 1,405 | 5 | `docling` / `ocr=True` |
| `hard_03_facial_patch_test_photo_highres.png` | 222,160 | 1400x1850 RGB | - | - | - | 图像多模态 / OCR |
| `hard_04_facial_visia_photo_tilted_blurry.jpg` | 87,060 | 1400x1850 RGB | - | - | - | 图像多模态 / OCR |
| `hard_05_facial_skincare_rx_partial_crop.jpg` | 91,632 | 1050x1150 RGB | - | - | - | 图像多模态 / OCR |
| `hard_06_scanned_medical_en.pdf` | 282,554 | 3 pages | 2 | 5,791 | 18 | `docling` / `ocr=True` |
| `hard_07_pictures_docx.docx` | 95,087 | 1 page | 0 | 635 | 1 | `python_docx_fallback` |
