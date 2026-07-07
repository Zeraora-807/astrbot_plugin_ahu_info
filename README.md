# 安徽大学教务查询 v3.0

从 Github 上的 Ahu_Plus 移植 AHU CAS/JW 登录与查询逻辑的 AstrBot 插件。

v3.0 将原本的纯文本回复升级为 Jinja2 HTML 卡片，并通过 Playwright 截图后以图片发送。若渲染失败，会自动降级为纯文本回复。

## 命令

- `绑定安大 学号 密码`：绑定账号。该命令只能私聊使用。
- `安大解绑`：删除当前 QQ 的绑定。
- `安大考试` / `安大考试 全部`：查询未结束或全部考试。
- `安大成绩` / `安大成绩 全部`：查询最新学期或全部成绩。
- `安大绩点`：查询 GPA、学分、专业排名。
- `安大课表 今天` / `安大课表 明天` / `安大课表 本周` / `安大课表 第N周`：查询课表。
- `安大学期`：查看教务系统可用学期 ID。
- `安大帮助`：显示帮助。

## 说明

插件使用 NapCat/OneBot 事件中的 `sender_id` 作为个人绑定键，并在开启 `enable_reply` 时使用引用回复。账号密码会保存在插件目录的 `data/user_bindings.json` 中，请确保部署环境可信。

## HTML 输出

- 模板位于 `templates/ahu_card.html`。
- 渲染工具位于 `libraries/template_renderer.py` 与 `libraries/playwright_renderer.py`。
- 需要安装 `jinja2` 和 `playwright`，并确保 AstrBot 运行环境可启动 Chromium。
- 如果 Playwright/Chromium 不可用，插件会记录 warning，并退回文字输出。
