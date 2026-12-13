# ProxyCanvas

ProxyCanvas 是一个本地优先的 AI 图片生成工作台。它把 APIMart、ChatGPT2API、CLIProxyAPI、Nanobanana2、Sousaku、LumaLabs、Lovart、WaveSpeed、Weavy、Kavilo、OiiOii 以及 OpenAI-compatible 自定义 API 接入同一个 Web 界面，用于提交生成任务、管理参考图、保存结果、整理本地图廊和查看账号/任务状态。

项目由 Python Flask 后端和 Vite + React 前端组成。任务记录、图廊元数据、缩略图缓存和生成图片默认保存在本机，适合长期维护个人图片生成工作流。

## 界面预览

| 图廊工作台 | 图片详情 |
| --- | --- |
| ![ProxyCanvas gallery UI](assets/web_ui.png) | ![ProxyCanvas image detail UI](assets/pic_ui.png) |

| 任务中心 | 账号池 |
| --- | --- |
| ![ProxyCanvas task UI](assets/task_ui.png) | ![ProxyCanvas account UI](assets/account_ui.png) |

| 自定义 API 接入 |
| --- |
| ![ProxyCanvas custom API provider UI](assets/custom_api_ui.webp) |

## 核心能力

- **统一生成入口**：在同一界面切换 provider、模型、比例、分辨率、质量、数量和参考图，支持 OpenAI-compatible 自定义 API。
- **本地图廊管理**：保存图片、Prompt、生成参数、原始 URL、本地路径、标签和收藏状态，支持瀑布流/分页浏览、搜索筛选和缩略图缓存。
- **批量整理**：支持多选勾选、框选、批量删除、批量打标签、批量收藏和批量导出。
- **连续编辑**：支持参考图生成、结果复用、蒙版/选区编辑和局部重绘。
- **任务中心**：记录后台任务、任务日志、执行状态、失败原因、结果预览和保存路径。
- **账号与配置管理**：支持 Sousaku token 导入、账号刷新、启用/禁用、删除、余额/额度展示，以及 provider、代理、保存目录、缩略图和并发参数配置。

## 快速开始

### Windows x64 免安装版

[直接下载 Windows ZIP](https://github.com/SeralMoni/ProxyCanvas/releases/latest/download/ProxyCanvas-Windows-x64.zip) · [查看发行记录和 SHA256](https://github.com/SeralMoni/ProxyCanvas/releases)

完整解压到可写目录，双击 `ProxyCanvas.exe`。无需安装 Python、Node.js 或 npm。程序仅在本机监听，默认使用 5700 端口，被占用时自动换端口。再次双击可重新打开浏览器。关闭网页后任务继续运行，从系统托盘退出程序。

首次使用请配置自己的渠道与账号。CLIProxyAPI、ChatGPT2API 等独立服务仍需自行提供。发行版不包含开发用的独立账号导入脚本或 Playwright 浏览器。

更新前退出程序并备份数据。替换 `ProxyCanvas.exe` 和整个 `_internal` 目录，保留 `config`、`data`、`gallery`、`runtime` 和自定义保存目录。请勿分享运行过的目录，其中可能含有个人凭据和作品。

### 从源码运行

环境要求：

- Python 3.10+
- Node.js 20+
- npm 10+

获取项目：

```powershell
git clone https://github.com/SeralMoni/ProxyCanvas.git
cd ProxyCanvas
```

安装依赖：

```powershell
cd backend_v2
pip install -r requirements.txt

cd ..\frontend_v2
npm install
```

启动后端：

```powershell
cd backend_v2
python -u app.py
```

启动前端：

```powershell
cd frontend_v2
npm run build
npm run preview
```

日常使用建议启动构建后的生产预览模式，内存占用和运行表现更接近正式环境。`npm run dev` 仅建议用于前端开发调试。

默认地址：

```text
前端: http://localhost:5380
后端: http://localhost:5700
```

Windows 用户也可以在安装依赖后运行 `start.bat`。脚本会启动后端，构建前端并在就绪后打开实际监听地址。如果配置了 CLIProxyAPI 或 ChatGPT2API 路径，也会一并启动对应服务。

### 构建和发布 Windows 版

在 Windows x64 上准备 Git、Python 3.11 x64 和 Node.js 22，提交更改后在仓库根目录运行 `python scripts/release/build.py`。构建使用 Git HEAD 导出的源码、独立依赖环境和公开配置模板，启动验证通过后将 ZIP 和 SHA256 输出到 `dist/`。

推送 `v` 开头的版本标签会触发 GitHub Actions，验证通过后发布到 Releases。在 Actions 中对分支手动运行可仅构建和下载产物。

## 配置

常用设置可以直接在前端设置页修改，包括 provider、Base URL、API Key、模型列表、代理、保存目录、缩略图和任务并发等参数。设置会写入本地配置文件。

Lovart 从「运行中心 → 账号池」发起 OAuth 授权。WaveSpeed 的 API Key 也在账号池添加。Weavy 刷新账号需要在本机配置 `api_key`，或设置 `WEAVY_FIREBASE_API_KEY` 环境变量。

首次启动后端时，程序从 `config/defaults/` 补齐 `config/` 下缺少的配置文件。已有文件保持原样。日常设置只修改本机文件，不要在默认模板和渠道预设中填写凭据。升级旧版前请在仓库外备份本机配置。

主要配置文件位于 `config/`，也可以手动编辑

- `config/app_settings.json`：端口、保存目录、代理、缩略图、图廊偏好、任务并发等运行设置。
- `config/providers.json`：provider 列表、Base URL、API Key、模型列表、前端参数控件和能力描述。
- `config/sousaku_config.json`：Sousaku token、账号轮换和 credit 估算配置。
- `config/lumalabs_config.json` 保存本机 LumaLabs 会话配置。

内置渠道在 `config/provider_catalog.json` 按展示顺序登记。后端据此返回账号管理方式、添加提示与标签样式，并读取日志颜色。前端加载前使用同一份目录作为回退。运行时名称和自定义颜色仍以 Provider 配置为准。账号服务和任务适配器在 `backend_v2/services/provider_registry.py` 注册。

Lovart、WaveSpeed 的预设分别保存在 `config/provider_presets/` 下。真实 API Key、Token 和 OAuth 凭据仅填写到本机，提交配置前保留无凭据的示例值。

常用 provider 配置示例：

```json
{
  "providers": {
    "apimart": {
      "baseUrl": "https://api.apimart.ai",
      "apiKey": "sk-your-token"
    },
    "openai": {
      "baseUrl": "http://127.0.0.1:8010/v1",
      "apiKey": "chatgpt2api",
      "defaultModel": "gpt-image-2"
    }
  }
}
```

图片保存路径默认是项目根目录下的 `gallery/`。图廊数据库和任务数据库默认保存在 `data/`。

## 本地数据

ProxyCanvas 默认把运行数据保存在本机，包括：

- 任务数据库：`data/jobs.sqlite`
- 图廊数据库：`data/gallery.sqlite`
- 生成图片：`gallery/`
- 导入图片：`gallery/imports/`
- 缩略图缓存：`gallery/thumbnails/`
- 账号缓存：`config/sousaku_accounts.json`

真实配置、SQLite 数据库、生成图片、缩略图缓存、日志和构建产物不应提交到 Git。仓库中的 `.gitignore` 已覆盖常见运行数据；如果新增本地配置或缓存目录，请同步确认忽略规则。

## 上游服务

ProxyCanvas 适配多个外部项目或服务，包括但不限于：

- [ChatGPT2API](https://github.com/basketikun/chatgpt2api)
- [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI)
- [Antigravity-Manager](https://github.com/lbjlaq/Antigravity-Manager)

外部服务的接口、模型能力和可用性可能变化；如果上游行为调整，ProxyCanvas 的适配层也可能需要同步更新。

## 免责声明

本项目仅供个人学习、技术研究与非商业性技术交流使用。

请遵守相关平台服务条款和当地法律法规。使用者应自行承担账号限制、额度损失、数据丢失以及违规使用导致的风险。

## License

MIT License
