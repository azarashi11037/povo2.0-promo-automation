# povo2.0 promo automation

简体中文 | [繁體中文](README.zh-Hant.md) | [日本語](README.ja.md) | [English](README.en.md)

自托管的 povo2.0 promo code 定时兑换工具。支持通过 GitHub Actions 完成邮箱验证码登录、AES-256-GCM 加密保存会话并按计划执行，也可以作为带局域网管理面板的 Docker 服务长期运行。

> [!NOTE]
> 非官方自托管工具，基于 povo2.0 移动端接口实现，与 povo2.0/KDDI 无关；接口可能随 App 更新变化，请自行备份并评估风险。本仓库作为源码与部署模板，实际运行的加密状态 `state/session.enc` 与 Secrets 建议保存在独立私有仓库中。

## 主要功能

- **两阶段邮箱 OTP 登录**：无需常驻 Android 虚拟机，直接在 GitHub Actions 完成登录；
- **端到端加密状态**：会话、设备信息、兑换码与排程均以 AES-256-GCM（scrypt 派生密钥）加密保存，明文仅存在于临时运行环境；
- **单次提交与防重机制**：定期刷新短期会话，到达目标分钟后最多提交一次；状态无法确认时进入 `unknown` 并暂停自动重试；
- **脱敏日志**：日志仅输出白名单状态字段，不打印令牌、设备 ID、用户 ID 或兑换码；
- **双部署模式**：支持 GitHub Actions 定时运行，也支持 Docker Worker + 局域网 Web 管理面板（默认绑定 `127.0.0.1`）；
- **质量保障**：CI 自动执行 `ruff`、`mypy --strict`、单元测试、Compose 校验与 Docker 镜像构建。

## GitHub Actions 快速开始

只需准备 povo2.0 登录邮箱、最新 6 位邮件验证码与可复用 promo code，通过 Repository Secrets 分两步完成初始化：

1. 使用本仓库模板创建或 Fork 你自己的仓库（推荐设为 **Private**）。
2. 在 **Settings → Actions → General → Workflow permissions** 开启 **Read and write permissions**。
3. 在 **Settings → Secrets and variables → Actions** 新增：
   - `POVO_BUNDLE_KEY`：至少 20 字符的随机密钥（长期保留）；
   - `POVO_LOGIN_EMAIL`：povo2.0 登录邮箱。
4. 运行 **Start povo2.0 email login**，等待验证码邮件。
5. 新增：
   - `POVO_LOGIN_OTP`：邮件中的最新 6 位验证码；
   - `POVO_PROMO_CODE`：promo code。
6. 在 15 分钟内运行 **Finish povo2.0 login and redeem once** 完成登录与首次兑换；成功后系统会自动将下次兑换设为「成功时刻 + 7 天 1 分钟」。
7. 确认 `state/session.enc` 生成后，删除 `POVO_LOGIN_EMAIL`、`POVO_LOGIN_OTP` 和 `POVO_PROMO_CODE`，仅保留 `POVO_BUNDLE_KEY`。

此后 **povo2.0 session keeper** 每小时检查一次，仅当距离目标时间不足 65 分钟时才刷新会话并等待至目标分钟提交，其余时间直接跳过。详细步骤与 Android 会话导入方式见 [GitHub Actions 使用说明](docs/GITHUB_ACTIONS.md)。

## Docker 自托管

适合在个人服务器或 NAS 上常驻运行 Worker 与局域网管理面板：

```bash
cp .env.example .env
python3 tools/init_data.py --data-dir ./data
cp /path/to/credentials.xml ./data/credentials.xml
cp /path/to/device.xml ./data/device.xml
chmod 600 ./data/*
docker compose up -d --build
```

打开 `http://127.0.0.1:17820/` 执行一次认证检查确认状态正常，随后在 `.env` 中启用自动兑换：

```dotenv
POVO_ENABLE_REDEMPTION=1
```

## 注意事项与已知限制

- 登录后接口不提供可靠的 promo 到期时间（JWT `exp` 仅代表短期登录令牌），排程以实际兑换成功时刻 + 7 天 1 分钟为准；
- 账户同时存在多个 add-on 时可能触发 `MULTIPLE_ADDONS_FOUND`（暂未自动处理）；
- GitHub Actions 定时任务可能存在排队延迟，追求准时与长期稳定建议使用 Docker 常驻模式；
- 请勿将 `.env`、`data/`、`*.xml`、明文状态或兑换码提交至 Git；更多安全细节见 [SECURITY.md](SECURITY.md)。

## 开发与测试

```bash
ruff format --check .
ruff check .
mypy
python3 -m unittest discover -s tests -v
docker compose config
docker compose build
```

## 贡献者

完整记录见 [CONTRIBUTORS.md](CONTRIBUTORS.md)。由 [@azarashi11037](https://github.com/azarashi11037) 维护，开发过程中借助了 [@codex](https://github.com/codex) 与 **Google Antigravity (AGY)** 的 AI 协作。

## 开源协议

[MIT License](LICENSE)
