# Job Hunter Agent（中澳外企求职云端 AI 助手）

基于你的简历（**陈恩铭｜AI 智能体开发 Python / Java 微服务 / 汇丰业务线 3 年经验**）定制的轻量级云端求职 Agent：

- **多源中澳外企岗位采集**：直连 Greenhouse / Lever / Ashby / SmartRecruiters / Workday 官方 ATS 接口（预置 55+ 家中澳外企与金融科技公司）+ 澳洲 SEEK / LinkedIn 公开检索 / Remote AI 源 + 预留 `POST /api/jobs/ingest` 外部投喂接口（方便后续接本地 Boss直聘 / 猎聘脚本）。
- **两阶段精准筛选（含澳洲 482 签证硬过滤）**：
  - Stage 1（0 Token 成本）：中澳地区识别、**自动剔除要求澳洲 Citizen / PR / NV1 Security Clearance / No Sponsorship 的岗位**、高亮 `482 Visa Sponsorship / Relocation`、去重与基于你技术栈的规则初筛。
  - Stage 2（统一 OpenAI 兼容 LLM）：支持 **Gemini / DeepSeek / 通义千问 Qwen / OpenAI** 一键切换，结合你的 `Pair Trading Agent / MarginRAG / 汇丰` 项目经历给出 0~100 匹配分、核心亮点与 Gap 分析。
- **飞书群聊双向深度交互（WebSocket 长连接模式）**：免公网域名、免 HTTPS 回调，每天 `08:30` / `18:30` 自动推送高匹配岗位卡片；可在群里点击按钮或直接回复，让 Agent 深度分析 JD、定制中英文简历 Bullet / Cover Letter / 打招呼话术、粘贴外部 JD 分析、动态增删外企清单。
- **多邮箱求职监控 + 人工审批发信**：每 15 分钟通过标准 IMAP 轮询（预置 163 邮箱 RFC 2971 ID 握手 + Gmail / Outlook），自动识别面试邀请 / HR 猎头联系 / 笔试 OA / Offer 并起草中英文回复，**必须经你在飞书点击「确认发送」或回复 `确认发送 #编号` 后才会真正通过 SMTP 发出**（内置防重复发信原子锁）。

---

## 早上醒来 3 分钟上线清单

### 第 1 步：准备 `.env` 配置

```bash
cd job-hunter-agent
cp .env.example .env
```

按需填入以下 3 组配置即可（不填 `LLM_API_KEY` 也能先用规则模式跑通）：

1. **大模型 API（任选其一，`.env.example` 已写好 4 套模板）**
   - **Gemini**：`LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`，`LLM_MODEL=gemini-2.5-flash`，填入 Google AI Studio Key。
   - **DeepSeek**：`LLM_BASE_URL=https://api.deepseek.com/v1`，`LLM_MODEL=deepseek-chat`，填入 DeepSeek Key。
   - **通义千问 Qwen**：`LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`，`LLM_MODEL=qwen-plus`。

2. **飞书自建应用机器人（WebSocket 长连接，无需域名）**
   1. 登录 [飞书开放平台](https://open.feishu.cn/app) → 创建「企业自建应用」→ 添加「机器人」能力。
   2. 在「权限管理」开通：`im:message`、`im:message:send_as_bot`、`im:message.group_at_msg:readonly`、`im:message.p2p_msg:readonly`、`im:chat:readonly`。
   3. 在「事件与回调」→ 订阅方式选择 **「使用长连接接收事件」**，添加事件 `im.message.receive_v1`，在「回调配置」添加 `card.action.trigger`（同样选长连接）。
   4. 发布一个测试版本，把机器人拉进你的个人求职飞书群，获取群 `chat_id`（`oc_xxxx`）。
   5. 在 `.env` 填入：
      ```env
      FEISHU_ENABLED=true
      FEISHU_APP_ID=cli_xxxx
      FEISHU_APP_SECRET=xxxx
      FEISHU_TARGET_CHAT_ID=oc_xxxx
      ```

3. **邮箱监控（163 / Gmail / Outlook）**
   - **163 邮箱**：网页版登录 163 邮箱 → 设置 → POP3/SMTP/IMAP → 开启 `IMAP/SMTP 服务` → 获取**客户端授权码**（注意：不是邮箱登录密码！）。
   - 在 `.env` 填入：
     ```env
     MAIL_163_ENABLED=true
     MAIL_163_ADDRESS=15011618015@163.com
     MAIL_163_PASSWORD=你的163授权码
     ```
   - 如需同时监控 Gmail / Outlook，直接开启 `MAIL_GMAIL_ENABLED=true` 或编辑 `config/mailboxes.yaml`。

### 第 2 步：一键启动（云端 Docker 或本地 Python）

**方式 A：Docker Compose（推荐云端 VPS 部署）**
```bash
docker compose up -d --build
docker compose logs -f
```

**方式 B：本地 Python 直接启动**
```bash
source .venv/bin/activate
pip install --no-deps -e .
job-hunter serve
```

启动后访问 `http://<你的服务器IP>:8000/docs` 即可查看 Swagger 接口文档与健康状态 `/health`。

---

## 飞书群常用指令

| 场景 | 飞书指令示例 |
|---|---|
| 岗位查看 & 手动抓取 | `推荐`、`推荐 au`、`推荐 cn`、`立即抓取` |
| 岗位深聊 & 简历定制 | `分析 #12`、`简历建议 #12`、`求职信 #12`，或直接粘贴一段 JD 文本 |
| 投递进度标记 | `收藏 #12`、`已投 #12`、`面试 #12`、`忽略 #12` |
| 邮箱检查 & 审批发信 | `查邮件`、`待审批`、`确认发送 #3`、`修改草稿 #3 补充我周三下午方便面试`、`取消发送 #3` |
| 动态维护外企清单 | `公司列表`、`添加公司 Canva smartrecruiters Canva AU,CN`、`删除公司 Canva` |
| 系统运行状态 | `状态`、`帮助` |

---

## 本地调试与扩展投喂（Boss直聘 / 猎聘等）

1. **命令行模拟飞书对话**（无需配飞书 Key 即可体验完整交互）：
   ```bash
   job-hunter chat
   ```
2. **命令行执行单次抓取 / 查邮件**：
   ```bash
   job-hunter crawl --ats-only
   job-hunter poll-mail
   ```
3. **外部脚本投喂接口（后续接本地 Boss直聘 / 猎聘）**：
   参考 `scripts/push_external_jobs_example.py`，向 `POST /api/jobs/ingest` POST JSON 即可复用全部去重、过滤、LLM 打分与飞书推卡能力。
