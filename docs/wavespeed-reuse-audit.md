# WaveSpeed 复用检查（2026-11-10）

本轮按用户要求统一 WaveSpeed 可复用的部分，并将凭据管理集中到账号池。检查范围包括界面、API、配置来源、账号状态、调度、参考图、结果文件、刷新和日志。

## 已接入的公共能力

| 范围 | 公共入口 | 本轮结果 |
| --- | --- | --- |
| 凭据与账号状态 | `AccountStore` / `ApiKeyAccountStore` | WaveSpeed 凭据、余额、停用及拒绝状态统一到账号文件；Kavilo、OiiOii、Weavy 的 JSON 读写也使用同一个公共原子写入实现，原有文件格式保留 |
| 原子文件写入 | `file_io.atomic_write_bytes()` | 账号 JSON、设置 JSON 和生成结果共用；处理 Windows 短暂文件占用，重试有明确上限 |
| 账号管理 API | `provider_accounts.ACCOUNT_SERVICES` 与三组通用路由 | WaveSpeed、Kavilo、OiiOii 共用导入、刷新、启停和删除分发及错误处理；OiiOii 手动签到保留协议专属入口 |
| 账号管理 UI | `AccountsPage` 与通用 Provider account API 函数 | 统一账号命名、按钮、导入提示、卡片操作和复制信息，不再维护 WaveSpeed 专属操作界面 |
| 设置页凭据 | `RuntimeProvider.accountsManaged` | 根据账号管理能力隐藏凭据输入，不向前端返回账号池原始 Key；WaveSpeed 设置接口拒绝凭据写入，模型与 Base URL 仍可配置 |
| 活动账号状态 | `AccountActivity` | WaveSpeed、Weavy、Kavilo、OiiOii 共用锁、占用集合、释放和运行状态 overlay；各自已有选择策略不互相替换 |
| API Key 预算与轮换 | `ApiKeyAccountPool` | 原 WaveSpeed 专用模块收敛成通用 API Key 账号池，状态走账号存储；保留预算预留、余额拒绝、限流、停用与原任务绑定语义 |
| 后台账号刷新 | `refresh_accounts_async()` | Sousaku、Hotgen、WaveSpeed 启动刷新复用入口；WaveSpeed 任务结束后只刷新对应账号，普通列表读取不阻塞网络 |
| 删除与恢复检查 | `jobs.store.bound_account_jobs()` | 通用查询已绑定的活动及可恢复任务；删除仍受活动租约和原任务凭据绑定保护 |
| 旧账号迁移 | `provider_registry.migrate_account_credentials()` | 先写入并校验账号文件，再清除 Provider 旧凭据字段；旧哈希、模型、余额与停用状态保留，旧状态表不再写入 |
| 图片文件处理 | `image_files.image_info()` / `save_generated_image()` | WaveSpeed、OpenAI-compatible、Weavy、Kavilo 共用保存和尺寸解析；OiiOii 共用信息解析；原字节与旧渠道命名规则保留 |
| 参考图 | `reference_library` / `reference_inputs` / `public_uploader` | 继续复用读取、压缩、并发上传与 URL 缓存；缓存按协议变体区分，换账号不重传 |
| 蒙版 | `image_files.prepare_mask_png()` | 共用缩放、羽化与 Alpha 保留 |
| 参数、模型和详情 | `model_payload`、`payloads/common`、模型配置和公共详情组件 | 保持既有公共转换、校验、设置编辑器和动态展示，不新增模型硬编码清单 |
| 任务与画廊 | `/api/jobs`、`JobStore`、`JobWorker`、公共结果结构 | 保持现有队列、状态、取消、恢复和本地画廊，不新增 WaveSpeed 任务系统 |
| 配色和日志 | `utils/providers.ts`、`app.log_event()` / `SCOPE_COLORS` | 继续使用公共登记与主题样式，不另建格式或颜色体系 |

## 必须保留的协议差异

- WaveSpeed 的 `/balance`、完整输入报价、签名上传、预测状态轮询及错误码解析属于适配器职责。OAuth/session 渠道的 SDK 不能替代这些协议调用。
- API Key 账号按美元报价和预留预算选择；OiiOii 等渠道现有的过期积分优先等选择策略保持原义，公共占用机制共用。
- WaveSpeed 的可恢复预测必须绑定创建它的账号；查询、下载失败不应改为新的生成请求。
- 原渠道的 SDK 下载与鉴权流程不强行替换；可共用的图片解析、原始文件保存、路径和结果元数据已接入公共入口。
- 旧 JSON 账号文件格式仍由各 SDK 需要的字段决定；共用存储代码和同步入口不等于强制所有协议使用相同凭据结构。

## 验证

- 已有 Kavilo / OiiOii 账号池和账号服务回归共 27 项通过。
- 项目外离线校验覆盖：幂等迁移、模型不变、原始 Key 不出现在设置响应、设置不能写凭据、新增/单账号定向刷新、并发增删与状态更新、停用持久化、活动/待恢复任务删除保护。
- WaveSpeed 离线链路覆盖：余额与报价门控、明确余额拒绝后换账号且不重传、并发上传全局上限、参考图顺序、跨任务缓存、未知余额、充值恢复、原账号继续查询。
- 图片校验覆盖 PNG/JPEG/WebP 原始字节与尺寸，公共路由覆盖导入、刷新、停用和删除错误处理。
- 前端 TypeScript 和真实 React 组件静态渲染检查通过：WaveSpeed 没有 Key 输入框，Base URL、模型和账号并发设置保留，其他 API 的 Key 设置保留。
- 验证使用临时文件和模拟上游，没有额外创建收费出图任务，没有在真实账号与图库上测试删除。
