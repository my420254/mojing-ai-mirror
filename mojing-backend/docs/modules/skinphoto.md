# `internal/skinphoto` 模块文档（面部局部照片裁剪与标准化代理）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go)

---

## 1. 模块职责与架构图

`internal/skinphoto` 提供 `POST /api/mojing/skin-photos/process` 接口，将小程序或硬件端提交的面部照片 URL 与关注部位（如“额头”、“脸颊”）转发至下游 Python 算法服务 `skin_photo_processor` 进行人脸检测、局部区域裁剪与标准化输出。

```mermaid
flowchart LR
    MiniApp["微信小程序 / 硬件端<br/>imageUrl + region"] -->|"POST /skin-photos/process"| PhotoH["skinphoto.Handler"]
    PhotoH -->|"region 缺省兜底为 额头"| PhotoH
    PhotoH -->|"upstream.Client"| PyPhoto["skin_photo_processor<br/>POST /api/process"]
    PyPhoto -->|"422 无人脸"| MapErr["mapSkinPhotoError()<br/>精准映射业务错误"]
    PyPhoto -->|"200 裁剪成功"| NormResp["归一化输出<br/>imageUrl / region / size / width / height"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant PhotoH as skinphoto.Handler
    participant PyPhoto as skin_photo_processor

    MiniApp->>PhotoH: POST /api/mojing/skin-photos/process {imageUrl, region}
    PhotoH->>PhotoH: 校验 imageUrl 非空 & 检查 client.Configured()
    PhotoH->>PhotoH: 清洗 region，为空时兜底为 defaultRegion("额头")
    PhotoH->>PyPhoto: PostJSON("/api/process", {image_url, region})
    alt 下游返回 422（未检测到清晰人脸）
        PyPhoto-->>PhotoH: 422 Unprocessable Entity
        PhotoH->>PhotoH: mapSkinPhotoError 映射为明确中文业务提示
    else 处理成功
        PyPhoto-->>PhotoH: 返回裁剪图地址与尺寸
        PhotoH-->>MiniApp: AppJSON 返回 {imageUrl, region, size, width, height}
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `defaultRegion` | 常量 (`"额头"`) | [handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L18) | 未传关注部位时的默认面部区域 |
| `Handler` / `New` / `Register` | 核心结构与路由 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L21-L33) | 挂载 `POST /skin-photos/process` |
| `processBody` | 请求体 DTO | [handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L37-L40) | 绑定 `imageUrl`（必填）与 `region` |
| `process` | 处理器 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L47+) | 参数清洗、上游调用与 `422` 无人脸错误精准映射 |

---

## 4. 结构体 / 类与字段参数详解

### `processBody`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L37-L40)）

| 字段 | JSON Tag | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `ImageURL` | `imageUrl` | `binding:"required"` | 待裁剪的面部原图链接 |
| `Region` | `region` | 可选（空则兜底 `"额头"`） | 面部局部区域名称 |

---

## 5. 核心函数与方法逐一剖析

1. **`process` & `mapSkinPhotoError`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/skinphoto/handler.go#L47+))
   - 当未配置 `skin_photo_processor` 地址时提前返回业务错 `SKIN_PHOTO_BASE_URL_REQUIRED`；
   - 将下游视觉算法的 `422` 无人脸错误单独翻译，而不是笼统报“系统异常”，提升用户重拍引导体验。

---

## 6. 设计原则与架构思路

- **业务语义错误显式映射**：算法服务的 `422` 属于用户拍照质量问题而非系统故障，经 `mapSkinPhotoError` 转换后可准确引导前端提示“请正对镜头重新拍摄”。

---

## 7. 生产防坑指南

1. **输入图片 URL 可达性**：传给 `skin_photo_processor` 的 `imageUrl` 必须确保算法容器内网或公网可下载（建议使用刚签发的临时下载签名 URL 或内部可解析地址）。

---

## 8. 高频面试八股关联

- **HTTP 状态码语义区分（`422` vs `400` vs `500`）**：`400` 表示语法/字段类型错误，`422` 表示格式正确但语义校验不通过（如图片中未检测到人脸），`500` 表示服务端故障。
