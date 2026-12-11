# WaveSpeed 图片渠道

在账号池选择 WaveSpeed，通过“添加账号”导入 API Key；支持批量添加、余额刷新、停用和删除。设置页只配置渠道接口、模型和生成参数，不再填写或保存账号凭据。设置接口也拒绝修改 WaveSpeed 凭据，返回的渠道信息不包含原始 Key。

多个 Key 共用同一个渠道，优先选择空闲 Key，同等负载时轮换。账号卡片显示每个 Key 的 USD 余额，不把美元当积分，也不虚构额度上限或合计可能共享的账户余额。三个预置模型为 GPT-Image-2.6 Flare、GPT-Image-2.6 Sunburst 和 Seedream 5.5。

内置渠道及模型定义位于 `config/provider_presets/wavespeed.json`，设置页保存的覆盖配置位于 `config/providers.json` 的 `providers.wavespeed`。两者使用同一套配置结构，不需要在 Python 或前端维护模型列表。WaveSpeed 与其他内置渠道一样受到删除保护。

## 配置字段

| 字段 | 用途 |
| --- | --- |
| `baseUrl` | WaveSpeed API 地址 |
| `configPath` | 账号池存储位置，默认 `config/wavespeed_accounts.json` |
| `perAccountLimit` | 每个账号同时运行的任务数，默认 1 |
| `uploadConcurrency` | 渠道内所有任务共用的参考图上传并发上限，默认 4 |
| `balanceCacheSeconds` | 余额查询缓存时长，默认 60 秒；账号页也可手动刷新 |
| `requestDefaults.enable_content_filter` | 内容过滤开关，默认布尔值 `false` |
| `models[].value`、`label` | 内部模型 ID、下拉框显示名 |
| `models[].routes.generate`、`edit` | 相对于 Base URL 的文生图、编辑接口路径 |
| `models[].defaults`、`controls` | 默认值、面板控件及可选值 |
| `models[].payload` | 上游参数名到面板参数名的映射 |
| `models[].constraints` | 固定张数、参考图上限、背景与输出格式的联动限制 |
| `models[].features` | 参考图和蒙版能力 |

`resolution` 在配置及面板中使用 `1K` 等显示值，适配器提交时转换成上游的 `1k`。Seedream 5.5 包含 `1K`、`1.5K`、`2K`、`3K`，支持透明 PNG；GPT 两个模型支持 `1K`、`2K`、`4K` 以及透明 PNG 蒙版。首版每个任务生成一张静态图片，GPT 可选 PNG/JPEG/WebP，Seedream 可选 PNG/JPEG。

WaveSpeed 设置页复用现有的模型可视化编辑组件，可以修改模型名称、接口路径、控件选项和默认值；折叠的“高级配置”入口保留完整模型 JSON 编辑能力。新增使用相同 WaveSpeed 协议的模型时，添加模型定义和两条接口路径即可。未编辑的路由、约束、能力及其他扩展字段在保存时保留。API Key 不应写进模型配置或提交到版本库。

## 账号迁移与同步

旧版 `providers.json` 的 `apiKey` / `apiKeys` 和 `jobs.sqlite.provider_key_state` 中的对应余额、停用状态会自动迁入账号文件。校验所有凭据已写入后才移除 Provider 中的旧字段；模型配置和任务中的凭据哈希保持不变。旧 SQLite 状态仅保留作迁移前记录，不再参与账号状态写入。重复启动不会重复导入，也不会复活已删除的账号。账号文件包含凭据，已加入 Git 忽略列表。

普通打开账号页直接读本地快照；手动刷新才请求上游。启动时后台刷新，任务查询/生成结束后在后台刷新对应账号；提交前继续按缓存有效期核对余额。新增账号只刷新新增项，单账号刷新只查询该账号。后台刷新复用公共并发限制与去重入口，不阻塞任务完成或页面读取。

账号 CRUD 复用 Kavilo / OiiOii 所用的同一组通用路由；占用计数、释放与锁复用 `AccountActivity`。API Key 的余额预算、明确拒绝后的选择与原任务凭据绑定放在通用 `ApiKeyAccountPool`，不再单独维护 `wavespeed_key_pool.py`。

生成结果的图片信息解析和原始字节保存复用 `image_files` 公共入口；HTTP 请求、上传票据、上游状态轮询和协议错误解析留在 WaveSpeed 适配器。

## 任务恢复

普通参考图超过 10 MiB 时，复用 `services.public_uploader._prepare_public_image()` 转为 WebP，质量从 95 起每次降低 5，最低 50，以压到 10 MiB 以内为目标；尺寸不变，图库原文件保持原样。10 MiB 及以下的参考图直接使用原始字节。蒙版单独处理为 PNG，保留 Alpha，不进入 WebP 压缩逻辑。压缩失败时沿用现有公共函数的原图回退行为，并记录日志。

参考图在创建出图任务之前处理并发上传，仍按原始参考图顺序提交给模型。多个任务共用上传并发上限，不会按任务数量无限增加上传线程。复用现有参考图库的 `public_urls` 缓存和公共 URL 有效期配置，缓存按渠道地址、普通图片/蒙版和羽化值区分；相同参考图同时被多个任务使用时只上传一次，换 Key 时复用已上传的地址。

未命中缓存时，先按处理后的文件名、字节数与 MIME 类型申请签名上传地址，再向存储端流式发送对应字节。每次重试会将流重新移至起点，保持完整文件与 Content-Length。申请上传地址的超时为连接 20 秒、读取 30 秒；图片传输的超时按渠道 `timeoutSeconds` 限制，上限为连接 60 秒、读取 300 秒。上传阶段遇到连接/读取超时、连接中断或 HTTP 408/500/502/503/504 时，单个阶段最多尝试 3 次，等待时支持取消任务。

存储直传的传输错误在重试耗尽后，100 MB 以内的图片会通过官方兼容接口 `media/upload/binary` 再尝试一次，由 WaveSpeed API 网关接收同一份已处理的文件字节，不重复压缩。两个路径共用同一个媒体请求方法、代理设置、Key 和取消检查。明确的存储 4xx 拒绝不会触发备用路径。遵循当前票据提供的完整 URL 和 headers，不改写存储域名；WaveSpeed API Key 仅发送给所配置的 API 地址。

错误中会区分申请上传地址、发送图片至存储和经 API 上传图片，并显示目标主机及底层超时或重置类型，不记录签名 URL 或 Key。认证、余额和 429 保持原有处理方式。这些重试仅用于上传，提交出图结果不明确时仍不重发。官方协议见 [Upload Files API](https://wavespeed.ai/docs/upload-files-api)。

生成结果下载复用同一个媒体请求方法，超时取渠道 `timeoutSeconds`，未配置时取公共任务超时；下载处不再单独设置连接/读取上限。最多尝试 3 次，重试使用剩余超时预算，处理连接/读取中断及 HTTP 408/429/500/502/503/504，等待时支持取消任务。下载不会给 CDN 附加 API Key，校验成功后才保存文件；失败时在记录中保留原任务 ID，原出图请求不会重发。

任务开始时读取上游余额缓存，上传完成后用完整输入向官方报价接口查询当前 Key 的实际报价。已知余额不足以支付报价时直接换 Key，不发送该 Key 的生成请求，也不重复上传参考图。未知余额不会当作零余额；报价服务暂时发生网络或服务端故障时保留原有提交能力，上游明确拒绝仍会阻止提交。

只将 Key 的哈希身份标识保存到任务记录，不在任务数据库中保存 Key 原文。账号凭据、余额快照、停用状态和拒绝原因统一由账号池管理，保存在 `config/wavespeed_accounts.json`；余额等状态按渠道地址区分。读写复用 `AccountStore`，与已有账号服务共用原子写入机制。已创建任务的查询、下载始终绑定原 Key，即使该 Key 已停用或余额不足也允许继续查询；账号页删除和设置页移除都检查未完成及待继续查询的任务。

没有取得任务 ID 且收到明确的认证/余额/限流拒绝时，可以选择下一个 Key。余额拒绝不会在固定五分钟后重新盲试，需余额查询确认增加或手动刷新后恢复；手动停用不会被余额刷新自动解除。限流按 Retry-After 冷却；认证失败等待有效凭据或刷新确认。提交前的 `ConnectTimeout` 表示连接尚未建立，使用原 Key 最多尝试 3 次；其他连接中断、读取超时、5xx 或缺少任务 ID 的响应不自动换 Key 重发。错误保留异常类型、HTTP 状态或上游明确返回的原因。任何响应只要已经提供任务 ID，就保留该 ID 并继续使用原 Key。

任务结束后保留本次记录和结果。再次出图请从生成页发起新任务。提交连接中断、没有取得任务 ID 时，需要先检查 WaveSpeed 历史记录，程序不会自动补发。

渠道总并发位于 `config/app_settings.json` 的 `jobs.providerLimits.wavespeed`，默认 10；也可以在任务设置中调整。实际并发同时受渠道总并发和每 Key 并发限制。

## 验证

```powershell
cd frontend_v2
pnpm build
```

复用范围、此次合并的重复实现以及仍独立的协议/Key 池/下载逻辑，见 `docs/wavespeed-reuse-audit.md`。
