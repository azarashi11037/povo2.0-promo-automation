# povo2.0 promo automation

[简体中文](README.md) | [繁體中文](README.zh-Hant.md) | 日本語 | [English](README.en.md)

povo2.0 の promo code をスケジュール通りに自動適用するためのセルフホスト型ツールです。GitHub Actions でのメール OTP ログイン・AES-256-GCM 暗号化保存・定期実行に加え、LAN 管理画面付きの Docker サービスとしても常駐運用できます。

> [!NOTE]
> povo2.0 モバイル向け非公開 API を利用する非公式ツールであり、povo2.0/KDDI とは無関係です。アプリ更新により動作が変わる可能性があるため、ご自身の判断と責任でご利用ください。本リポジトリはソースとテンプレート用です。実際の暗号化状態 `state/session.enc` と Secrets は独立したプライベートリポジトリで管理することを推奨します。

## 主な機能

- **2 段階メール OTP ログイン**：Android VM を常時起動せずに GitHub Actions 上でログインを完結
- **エンドツーエンド暗号化**：セッション・端末情報・コード・スケジュールを AES-256-GCM（scrypt 鍵導出）で暗号化保存し、平文は一時実行環境のみに保持
- **単一送信と重複防止**：短期セッションを定期更新し、予定時刻の到来後に最大 1 回のみ送信。結果不明時は `unknown` へ移行して自動再試行を停止
- **許可リスト方式のログ**：トークン・端末 ID・ユーザー ID・コードを出力しない安全なログ設計
- **2 つの運用モード**：GitHub Actions での定期実行、または Docker Worker + LAN 管理画面（既定は `127.0.0.1` バインド）
- **品質チェック**：CI で `ruff`、`mypy --strict`、単体テスト、Compose 検証、Docker ビルドを自動実行

## GitHub Actions クイックスタート

povo2.0 のログイン用メールアドレス、最新の 6 桁 OTP、再利用可能な promo code を用意し、Repository Secrets を使って 2 段階で初期化します。

1. このテンプレートから自分のリポジトリを作成または Fork します（**Private** 推奨）。
2. **Settings → Actions → General → Workflow permissions** で **Read and write permissions** を有効にします。
3. **Settings → Secrets and variables → Actions** に次を追加します：
   - `POVO_BUNDLE_KEY`：20 文字以上のランダムな暗号化キー（長期保管）
   - `POVO_LOGIN_EMAIL`：povo2.0 ログイン用メールアドレス
4. **Start povo2.0 email login** を実行し、OTP メールを待ちます。
5. メール受信後、次を追加します：
   - `POVO_LOGIN_OTP`：最新メールの 6 桁 OTP
   - `POVO_PROMO_CODE`：promo code
6. 15 分以内に **Finish povo2.0 login and redeem once** を実行してログインと初回適用を完了します。成功時刻の 7 日 1 分後が次回予定として自動設定されます。
7. `state/session.enc` が作成されたことを確認したら、`POVO_LOGIN_EMAIL`、`POVO_LOGIN_OTP`、`POVO_PROMO_CODE` を削除し、`POVO_BUNDLE_KEY` のみ残します。

以後は **povo2.0 session keeper** が毎時チェックし、予定時刻の 65 分前以内に入ったときだけセッションを更新して待機・送信します。詳細は [GitHub Actions ガイド](docs/GITHUB_ACTIONS.ja.md) を参照してください。

## Docker セルフホスト

自宅サーバーや NAS で常駐運用したい場合の構成です：

```bash
cp .env.example .env
python3 tools/init_data.py --data-dir ./data
cp /path/to/credentials.xml ./data/credentials.xml
cp /path/to/device.xml ./data/device.xml
chmod 600 ./data/*
docker compose up -d --build
```

`http://127.0.0.1:17820/` で認証チェックが通ることを確認してから、`.env` で自動適用を有効にします：

```dotenv
POVO_ENABLE_REDEMPTION=1
```

## 注意点と既知の制限

- ログイン API から既存 promo の正確な有効期限は取得できないため（JWT `exp` は短期トークン期限）、次回予定は適用成功時刻 + 7 日 1 分で計算します
- 複数の add-on が同時に有効なアカウントでは `MULTIPLE_ADDONS_FOUND` が返る場合があります（未対応）
- GitHub Actions の cron は遅延する場合があるため、安定した常駐運用には Docker モードを推奨します
- `.env`、`data/`、`*.xml`、平文状態、コードは Git にコミットしないでください。セキュリティ詳細は [SECURITY.md](SECURITY.md) を参照してください

## 開発・テスト

```bash
ruff format --check .
ruff check .
mypy
python3 -m unittest discover -s tests -v
docker compose config
docker compose build
```

## コントリビューター

詳細は [CONTRIBUTORS.md](CONTRIBUTORS.md) を参照してください。[@azarashi11037](https://github.com/azarashi11037) がメンテナンスしており、開発には [@codex](https://github.com/codex) および **Google Antigravity (AGY)** の AI アシストを活用しています。

## ライセンス

[MIT License](LICENSE)
