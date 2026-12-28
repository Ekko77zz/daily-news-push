# 每日微信新闻早报（云端零运维版）

每天早上北京时间 **09:00**，自动将精选国内外时政要闻与 AI 科技资讯推送到你的个人微信。  
**零服务器成本、零域名成本、不依赖任何第三方商业推送中介**——全部运行在一个公开（Public）GitHub 仓库上，电脑关机也能准时送达。

---

## 1. 核心亮点与项目架构

- **直连微信官方测试号**：个人微信扫码 1 分钟开通，免营业执照、免固定 IP 白名单，卡片单字段严格控制 `<= 18` 字防止官方截断；主流程异常自动发送微信告警卡片。
- **每日独立自包含网页（`reports/YYYY-MM-DD.html`）**：零外部 CDN / 字体依赖，所有样式与交互 JS 内联，微信内置浏览器秒开；支持 **30 秒今日核心导读**、深浅色护眼模式切换、板块 Tab 筛选（全部 / AI 与科技 / 国内外要闻）、合并媒体来源标签、阅读原文与一键复制原文链接。
- **Gemini 智能总编 + 跨日去重**：使用最新官方 `google-genai` SDK（Interactions API，默认 `gemini-helium`），一次吞吐全量候选新闻，完成英文编译、同事件跨源合并、过滤八卦/体育/促销水贴，并配合 `data/seen_history.json` 进行近 7 天跨日去重；同时内置 OpenAI 兼容备用驱动。
- **08:40 构建 + 09:00 卡点推送**：GitHub Actions 每日北京时间 `08:40`（`00:40 UTC`）自动抓取、编译、部署至 `gh-pages` 分支并轮询确认网页 HTTP 200 可访问，精准等待至 `09:00:00` 触发微信卡片推送。

```text
daily-news-push/
├── .github/workflows/daily_news.yml  # 云端定时调度、Pages 部署、历史回写与 09:00 卡点推送
├── config.yaml                       # 【日常唯一需改文件】全中文注释：信源、条数、屏蔽词与时间配置
├── data/seen_history.json            # 近 7 天已推送新闻指纹库（Actions 自动更新回写）
├── reports/                          # 运行时生成每日独立早报 HTML 与元数据
├── src/
│   ├── config_loader.py              # 配置校验、密钥加载与 GitHub Pages 地址推导
│   ├── fetcher.py                    # 异步并发 RSS/Atom 抓取、单源超时隔离与 HTML 清洗
│   ├── dedup.py                      # URL 规范化、中英标题相似度与 7 天历史去重
│   ├── curator.py                    # Gemini (gemini-helium) 主驱动 + OpenAI 兼容备用驱动
│   ├── renderer.py                   # 自包含移动端早报 HTML 渲染（零外链）
│   ├── notifier.py                   # 微信测试号 token 刷新、18 字截断与失败告警推送
│   └── main.py                       # CLI 编排：--dry-run / --build-only / --notify-only / --alert-only
└── tests/                            # 离线单元测试套件
```

---

## 2. 上线前准备（约 5 分钟）

### 第一步：1 分钟开通微信官方「接口测试号」

1. 浏览器打开微信公众平台接口测试账号申请页：  
   <https://mp.weixin.qq.com/debug/cgi-bin/sandbox?t=sandbox/login>
2. 点击页面上的 **登录**，用你**本人接收早报的微信**扫码确认登录。
3. 登录成功后，在页面顶部 **测试号信息** 区域记录两个参数：
   - **`appID`** → 对应后续的 `WECHAT_APP_ID`
   - **`appsecret`** → 对应后续的 `WECHAT_APP_SECRET`
4. 下拉找到 **测试号二维码**，用你的个人微信扫码关注该测试号。关注后，右侧 **用户列表** 会立即出现一条记录，复制里面的 **`微信号`（即 OpenID，形如 `o6_bmjrPTlm6_2sgVt7hMZOPfL2M`）** → 对应后续的 `WECHAT_OPENID`。
5. 继续下拉找到 **模板消息接口**，点击 **新增测试模板**：
   - **模板标题**：`每日早报`
   - **模板内容**（请**直接完整复制**下方代码块粘贴进去，注意保留 `{{...DATA}}` 大括号格式）：

```text
📅 每日早报 · {{date.DATA}}
🤖 科技：{{tech_top.DATA}}
🌍 要闻：{{world_top.DATA}}
📊 收录：{{summary.DATA}}
👉 点击卡片阅读今日完整独立早报
```

6. 提交后，在列表中复制生成的 **模板 ID** → 对应后续的 `WECHAT_TEMPLATE_ID`。

> **提示**：测试号卡片跳转链接由 GitHub Pages 自动生成，无需在微信测试号后台配置网页授权域名。

---

### 第二步：免费获取 Google Gemini API Key

1. 打开 Google AI Studio：<https://aistudio.google.com/apikey>
2. 使用 Google 账号登录后点击 **Create API key**。
3. 复制生成的 API Key → 对应后续的 `GEMINI_API_KEY`。

#### 可选：使用 OpenAI 兼容接口（备用 / 切换驱动）
如果希望使用 DeepSeek、SiliconFlow、OpenRouter、OpenAI 或自建中转服务：
- **仅作备用兜底**：保留 `config.yaml` 中的 `ai.provider: "gemini"`，额外配置 `OPENAI_API_KEY`（以及可选 `OPENAI_BASE_URL`、`OPENAI_MODEL`）。当 Gemini 重试耗尽时会自动切换备用驱动。
- **直接切换为主驱动**：在 `config.yaml` 中将 `ai.provider` 改为 `"openai_compatible"`，并配置对应环境变量即可。

---

### 第三步：创建 GitHub 仓库并配置 Secrets

1. 将本项目上传（Push）或 Fork 到你的 GitHub 账号下（建议设为 **Public** 仓库，即可免费享受无限 GitHub Actions 运行时长与免费 GitHub Pages 托管）。
2. 进入仓库页面顶部 **Settings** → 左侧 **Secrets and variables** → **Actions** → 点击 **New repository secret**，对照下表逐一添加：

| Secret 名称 | 是否必填 | 说明与获取来源 |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | 必填* | Google AI Studio 申请的 Gemini API Key（若改用 OpenAI 兼容主驱动则填 `OPENAI_API_KEY`） |
| `WECHAT_APP_ID` | **必填** | 微信测试号页面顶部的 `appID` |
| `WECHAT_APP_SECRET` | **必填** | 微信测试号页面顶部的 `appsecret` |
| `WECHAT_OPENID` | **必填** | 扫码关注测试号后，用户列表中的 `微信号`（OpenID） |
| `WECHAT_TEMPLATE_ID` | **必填** | 微信测试号后台新建的早报模板 ID |
| `OPENAI_API_KEY` | 可选 | OpenAI 兼容备用驱动 Key |
| `OPENAI_BASE_URL` | 可选 | 兼容接口地址，默认 `https://api.openai.com/v1` |
| `OPENAI_MODEL` | 可选 | 兼容接口模型名，默认 `gpt-4o-mini` |
| `WECHAT_ALERT_TEMPLATE_ID` | 可选 | 单独的告警模板 ID；留空时自动复用 `WECHAT_TEMPLATE_ID` |
| `PAGES_BASE_URL` | 可选 | 仅当绑定了自定义域名时填写（如 `https://news.example.com`，末尾不加 `/`）；留空则自动推导 `https://<用户名>.github.io/<仓库名>` |

---

### 第四步：手动试跑一次并开启 GitHub Pages（`gh-pages` 分支）

1. 打开仓库的 **Actions** 标签页，在左侧选中 **每日微信新闻早报**。
2. 点击右侧 **Run workflow**：
   - 保持 `skip_wait` 为勾选状态（`true`，跳过 09:00 等待并立即推送测试）
   - `dry_run` 保持不勾选（`false`）
   - 点击 **Run workflow** 运行。
3. 等待首次运行完成 Deploy 步骤（首次运行时会自动创建 `gh-pages` 分支）。
4. 进入仓库 **Settings** → 左侧 **Pages**：
   - **Build and deployment → Source** 选择 **Deploy from a branch**
   - **Branch** 选择 **`gh-pages`**、目录选择 **`/ (root)`**，点击 **Save**。
5. 此后 Actions 轮询到页面返回 `HTTP 200` 后，你的微信就会立刻收到第一张早报卡片！以后每天早上 **08:40** 云端自动构建、**09:00:00** 准时送达。

---

## 3. 本地开发与调试指南

### 安装依赖

```bash
python -m pip install -r requirements.txt
```

如需运行自动化单元测试：

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -v
```

### 配置本地环境变量

复制 `.env.example` 为 `.env` 并填入你的密钥（`.env` 已被 `.gitignore` 忽略，不会误提交）：

```bash
cp .env.example .env
```

### 常用调试命令

1. **本地试跑生成早报网页（推荐首次调试使用）**：  
   执行真实 RSS 抓取 + AI 编译 + HTML 渲染到 `reports/YYYY-MM-DD.html`，**不推送微信、不等待 09:00、不修改 `data/seen_history.json`**：
   ```bash
   python -m src.main --dry-run
   ```
   运行完成后直接用浏览器打开 `reports/YYYY-MM-DD.html` 即可预览桌面与手机端排版效果。

2. **本地完整流水线并立即推送测试（跳过 09:00 等待与线上网页轮询）**：  
   ```bash
   python -m src.main --no-wait --skip-page-check
   ```

3. **指定日期或自定义配置文件运行**：  
   ```bash
   python -m src.main --dry-run --date 2026-12-28 --config config.yaml --output-dir reports
   ```

4. **单独测试微信失败告警卡片**：  
   ```bash
   python -m src.main --alert-only --error-msg "本地告警链路测试"
   ```

---

## 4. 日常定制 `config.yaml`

`config.yaml` 内附全中文注释，无需改动 Python 代码即可随时在 GitHub 网页端直接编辑：

- **增删/停用 RSS 源**：在 `sources:` 列表下新增条目，或将不想看的源改为 `enabled: false`。
- **调整早报篇幅**：修改 `filters.ai_tech_min/max`、`world_politics_min/max` 与 `total_min/max`。
- **补充屏蔽词或关注词**：编辑 `filters.blocked_keywords`（如带货/娱乐/体育关键词）与 `filters.focus_keywords`（如大模型/算力/宏观政策等加权主题）。
- **修改推送时间或时区**：调整 `schedule.timezone` 与 `schedule.target_push_time`（需与 `.github/workflows/daily_news.yml` 中的 `cron` 提前量配合）。
