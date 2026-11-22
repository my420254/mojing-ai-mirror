# 正面人脸测试集说明 (`eval/fixtures/faces/`)

- **来源**：GitHub 开源项目 [`faker-js/assets-person-portrait`](https://github.com/faker-js/assets-person-portrait)（通过 jsDelivr CDN 下载）。
- **规格**：4 张 1024×1024 正面清晰人像 JPEG（`face_female_01.jpg` ~ `03.jpg`、`face_male_01.jpg`），均为合成/开源测试人像，不含真实用户人脸隐私。
- **用途**：用于测肤图像质量校验（`Mojing/utils/image_quality.py`）、多模态测肤流水线（`skin_analysis`）、以及后续肌肤日记与深度报告端到端实验（默认小样本单张/双张运行，控制 API 成本）。
