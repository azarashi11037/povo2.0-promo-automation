# povo2.0 promo automation

[简体中文](README.md) | 繁體中文 | [日本語](README.ja.md) | [English](README.en.md)

自行託管的 povo2.0 promo code 定時兌換工具。支援透過 GitHub Actions 完成電子郵件驗證碼登入、以 AES-256-GCM 加密保存工作階段並依排程執行，也可作為附帶區域網路管理面板的 Docker 服務長期運行。

> [!NOTE]
> 非官方自行託管工具，基於 povo2.0 行動端介面實作，與 povo2.0/KDDI 無關；介面可能隨 App 更新而變動，請自行備份並評估風險。本倉庫作為原始碼與部署範本，實際運行的加密狀態 `state/session.enc` 與 Secrets 建議保存在獨立私有倉庫中。

## 主要功能

- **兩階段電子郵件 OTP 登入**：不需常駐 Android 虛擬機，直接在 GitHub Actions 完成登入；
- **端對端加密狀態**：工作階段、裝置資訊、兌換碼與排程皆以 AES-256-GCM（scrypt 衍生金鑰）加密保存，明文僅存在於臨時執行環境；
- **單次提交與防重機制**：定期刷新短期工作階段，到達目標分鐘後最多提交一次；結果不明確時進入 `unknown` 並停止自動重試；
- **脫敏日誌**：日誌僅輸出白名單狀態欄位，不印出權杖、裝置 ID、使用者 ID 或兌換碼；
- **雙部署模式**：支援 GitHub Actions 定時執行，也支援 Docker Worker + 區域網路 Web 管理面板（預設綁定 `127.0.0.1`）；
- **品質保障**：CI 自動執行 `ruff`、`mypy --strict`、單元測試、Compose 驗證與 Docker 映像建置。

## GitHub Actions 快速開始

只需準備 povo2.0 登入電子郵件、最新 6 位郵件驗證碼與可重複使用的 promo code，透過 Repository Secrets 分兩步驟完成初始化：

1. 使用本倉庫範本建立或 Fork 自己的倉庫（建議設為 **Private**）。
2. 在 **Settings → Actions → General → Workflow permissions** 開啟 **Read and write permissions**。
3. 在 **Settings → Secrets and variables → Actions** 新增：
   - `POVO_BUNDLE_KEY`：至少 20 字元的隨機金鑰（長期保留）；
   - `POVO_LOGIN_EMAIL`：povo2.0 登入電子郵件。
4. 執行 **Start povo2.0 email login**，等待驗證碼郵件。
5. 新增：
   - `POVO_LOGIN_OTP`：郵件中最新的 6 位驗證碼；
   - `POVO_PROMO_CODE`：promo code。
6. 在 15 分鐘內執行 **Finish povo2.0 login and redeem once** 完成登入與首次兌換；成功後系統會自動將下次兌換設為「成功時刻 + 7 天 1 分鐘」。
7. 確認 `state/session.enc` 產生後，刪除 `POVO_LOGIN_EMAIL`、`POVO_LOGIN_OTP` 與 `POVO_PROMO_CODE`，只保留 `POVO_BUNDLE_KEY`。

之後 **povo2.0 session keeper** 每小時檢查一次，僅在距離目標時間不足 65 分鐘時才刷新工作階段並等待至目標分鐘提交，其餘時間直接跳過。完整步驟與 Android 工作階段匯入方式請見 [GitHub Actions 使用說明](docs/GITHUB_ACTIONS.zh-Hant.md)。

## Docker 自行託管

適合在個人伺服器或 NAS 上常駐運行 Worker 與區域網路管理面板：

```bash
cp .env.example .env
python3 tools/init_data.py --data-dir ./data
cp /path/to/credentials.xml ./data/credentials.xml
cp /path/to/device.xml ./data/device.xml
chmod 600 ./data/*
docker compose up -d --build
```

開啟 `http://127.0.0.1:17820/` 執行一次認證檢查確認狀態正常，接著在 `.env` 啟用自動兌換：

```dotenv
POVO_ENABLE_REDEMPTION=1
```

## 注意事項與已知限制

- 登入後介面不提供可靠的 promo 到期時間（JWT `exp` 僅代表短期登入權杖），排程以實際兌換成功時刻 + 7 天 1 分鐘為準；
- 帳戶同時存在多個 add-on 時可能觸發 `MULTIPLE_ADDONS_FOUND`（暫未自動處理）；
- GitHub Actions 排程可能存在排隊延遲，追求準時與長期穩定建議使用 Docker 常駐模式；
- 請勿將 `.env`、`data/`、`*.xml`、明文狀態或兌換碼提交至 Git；更多安全細節請見 [SECURITY.md](SECURITY.md)。

## 開發與測試

```bash
ruff format --check .
ruff check .
mypy
python3 -m unittest discover -s tests -v
docker compose config
docker compose build
```

## 貢獻者

完整記錄見 [CONTRIBUTORS.md](CONTRIBUTORS.md)。由 [@azarashi11037](https://github.com/azarashi11037) 維護，開發過程中借助了 [@codex](https://github.com/codex) 與 **Google Antigravity (AGY)** 的 AI 協作。

## 授權條款

[MIT License](LICENSE)
