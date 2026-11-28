# `internal/media` 模块文档（火山引擎 TOS 对象存储、预签名直传与资产生命周期）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/media/handler.go)、[tos.go](file:///home/yang/mojing/mojing-backend/internal/media/tos.go)、[store.go](file:///home/yang/mojing/mojing-backend/internal/media/store.go)、[avatar.go](file:///home/yang/mojing/mojing-backend/internal/media/avatar.go)、[capture.go](file:///home/yang/mojing/mojing-backend/internal/media/capture.go)、[upload.go](file:///home/yang/mojing/mojing-backend/internal/media/upload.go)、[refresh_download.go](file:///home/yang/mojing/mojing-backend/internal/media/refresh_download.go)、[public.go](file:///home/yang/mojing/mojing-backend/internal/media/public.go)、[stable.go](file:///home/yang/mojing/mojing-backend/internal/media/stable.go)

---

## 1. 模块职责与架构图

`internal/media` 管理用户头像、测肤拍照、聊天图片与硬件魔镜抓拍照片的上传、存储、元数据落库、预签名刷新和稳定 URL 访问代理。底层基于火山引擎对象存储（TOS SDK V2）实现客户端/硬件直传，同时为无公网 TOS 访问能力的小程序开发调试场景提供本地安全代理视图。

```mermaid
flowchart TB
    Client["微信小程序 / 硬件魔镜"] -->|"1. 申请上传 / 直传表单"| MediaHandler["media.Handler"]
    AuthMod["auth.Authenticator"] -->|"UploadUserImage 接口"| MediaHandler
    DeviceMod["device.Handler"] -->|"CaptureUpload / StableURL"| MediaHandler
    MediaHandler -->|"sync.Once 懒加载"| TosClient["tos.ClientV2<br/>预签名 PUT / GET"]
    MediaHandler -->|"读写资产元数据"| AssetDB["PostgreSQL<br/>media_assets 表"]
    Client -->|"2. PUT upload_url 直传字节流"| VolcTOS["火山引擎 TOS 存储桶"]
    Client -->|"3. GET /media/assets/:id<br/>或刷新下载签名"| MediaHandler
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as 小程序/虚拟魔镜
    participant MediaH as media.Handler
    participant PgDB as PostgreSQL(media_assets)
    participant VolcTOS as 火山引擎TOS

    Note over Client,VolcTOS: 流程一：预签名直传（Upload / Capture）
    Client->>MediaH: POST /media/upload 或硬件请求抓拍签名
    MediaH->>MediaH: 校验 MIME 白名单与文件大小上限
    MediaH->>MediaH: presignedURL("PUT", objectKey, mimeType)
    MediaH->>PgDB: 插入 media_assets 记录（含 object_key、status、归属 user_id）
    MediaH-->>Client: 返回 asset_id, upload_url, stable_url
    Client->>VolcTOS: HTTP PUT upload_url (携带精确 Content-Type 头)
    VolcTOS-->>Client: 200 OK

    Note over Client,VolcTOS: 流程二：稳定链接访问与下载签名刷新
    Client->>MediaH: GET /media/assets/:id 或 POST /media/refresh-download
    MediaH->>PgDB: 校验资产归属权与未删除状态
    MediaH->>MediaH: presignedURL("GET", objectKey, "") (默认 TTL 300s)
    MediaH-->>Client: 302 重定向到签名 URL 或返回新 signed_url JSON
```

---

## 3. 文件与组件清单

| 文件 | 核心职责 |
| :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/media/handler.go) | 定义 `Handler` 结构体、`New` 构造及所有媒体路由注册 |
| [tos.go](file:///home/yang/mojing/mojing-backend/internal/media/tos.go) | 封装 `tosStore`、`sync.Once` 懒加载 `tos.ClientV2` 与 `presignedURL` 签名生成 |
| [store.go](file:///home/yang/mojing/mojing-backend/internal/media/store.go) | 封装 `media_assets` 表元数据 CRUD 与资产所有权校验 |
| [avatar.go](file:///home/yang/mojing/mojing-backend/internal/media/avatar.go) | 实现 `auth.AvatarUploader` 接口，服务端代理上传头像并返回 `stable_url` |
| [capture.go](file:///home/yang/mojing/mojing-backend/internal/media/capture.go) | 为硬件魔镜 `capture_photo` 指令生成带时效的抓拍上传预签名 URL 与资产记录 |
| [upload.go](file:///home/yang/mojing/mojing-backend/internal/media/upload.go) | 处理用户图片上传与预签名发放 |
| [refresh_download.go](file:///home/yang/mojing/mojing-backend/internal/media/refresh_download.go) | 为历史会话/测肤照片批量刷新即将过期的临时下载预签名 URL |
| [public.go](file:///home/yang/mojing/mojing-backend/internal/media/public.go) | 提供 `/media/assets/:id` 稳定路径访问与权限校验重定向 |
| [stable.go](file:///home/yang/mojing/mojing-backend/internal/media/stable.go) | 统一拼接并解析跨端稳定的媒体资源引用 URL |

---

## 4. 结构体 / 类与字段参数详解

### `tosStore`（[tos.go](file:///home/yang/mojing/mojing-backend/internal/media/tos.go#L17-L21)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `bucket` | `string` | 火山引擎 TOS 存储桶名称（`PhotoBucket`） |
| `client` | `*tos.ClientV2` | 线程安全的 TOS Go SDK V2 客户端，通过 `sync.Once` 单例初始化 |
| `ttl` | `int` | 下载预签名默认有效期（秒，未配置或 `<=0` 时回落为 `defaultDownloadPresign=300`） |

---

## 5. 核心函数与方法逐一剖析

1. **`tosClient()`** ([tos.go](file:///home/yang/mojing/mojing-backend/internal/media/tos.go#L34-L54))
   - 先校验 `h.volc.Configured()`（缺少 AK/SK/Bucket 时返回业务错误 `MEDIA_STORAGE_UNCONFIGURED` 而不是崩溃）；再通过 `h.tosOnce.Do` 并发安全地构造带代理支持的 `tos.ClientV2`。
2. **`presignedURL(method, objectKey, mimeType)`** ([tos.go](file:///home/yang/mojing/mojing-backend/internal/media/tos.go#L59-L79))
   - 自动剥离 `objectKey` 前导 `/` 防止双斜杠导致签名不匹配；
   - 当 `method == "PUT"` 且提供 `mimeType` 时，强制将 `Content-Type` 写入 `input.Header` 参与 HMAC 签名计算，防止客户端上传非图片文件绕过类型限制。

---

## 6. 设计原则与架构思路

- **控制面与数据面分离（Presigned Direct Upload）**：大文件字节流不经过 Go 业务服务器内存和带宽，由小程序/硬件拿到预签名 URL 后直接 PUT 到火山 TOS，极大降低网关负载。
- **稳定引用 + 动态签名（Stable URL Pattern）**：数据库与聊天记录中持久化稳定逻辑 URL（`/media/assets/<id>`），避免预签名过期后历史聊天记录图片裂图。

---

## 7. 生产防坑指南

1. **PUT 预签名 `Content-Type` 严格一致**：生成预签名时若把 `Content-Type` 纳入签名头，客户端（包括 `virtual-mirror` 的 `httpx.put`）上传时必须携带一模一样的 `Content-Type` 请求头，否则 TOS 会返回 `403 SignatureDoesNotMatch`。
2. **未配置 TOS 时的局部降级**：通过懒加载 `tosOnce` 检查配置，使得本地无 TOS 凭证运行非媒体接口测试时进程仍可正常启动。

---

## 8. 高频面试八股关联

- **对象存储客户端直传架构（OSS/S3/TOS Presigned URL）**：如何兼顾私钥不泄露、带宽不经过业务服务器以及 MIME/大小约束。
- **`sync.Once` 实现线程安全懒加载**：相比双重检查锁（DCL），Go 标准库 `sync.Once` 通过原子标志位与互斥锁保证内存可见性且代码简洁无 bug。
