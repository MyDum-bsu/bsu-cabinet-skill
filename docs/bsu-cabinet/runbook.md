# Runbook: `bsu-auth`, `bsu-http`, `bsu-dump`

## Установка и синхронизация скилла

```bash
cd bsu-cabinet && uv sync --extra dev
ln -sfn "$(pwd)/../.agents/skills/bsu-cabinet" ~/.agents/skills/bsu-cabinet
ln -sfn "$(pwd)/.venv/bin/bsu-auth" ~/.local/bin/bsu-auth
ln -sfn "$(pwd)/.venv/bin/bsu-http" ~/.local/bin/bsu-http
ln -sfn "$(pwd)/.venv/bin/bsu-dump" ~/.local/bin/bsu-dump
```

## Быстрый цикл работы

```bash
bsu-auth creds <login>                      # 1 раз: пароль в keyring ОС, логин в ~/.bsu-cabinet/login
bsu-auth check                              # проверить сохранённую cookie-сессию (~100 мс)
bsu-auth login --sms manual                 # прямой HTTP-вход + ручной 4-значный SMS
bsu-auth login --sms adb --adb-serial <id>  # авто-SMS только с явно выбранного телефона
bsu-auth login --headed                     # запасной вход через Chrome (1280x900)

bsu-http get /Teacher/PersonalPlan --out ~/.bsu-cabinet/live/plan.html
bsu-dump html ~/.bsu-cabinet/live/plan.html > ~/.bsu-cabinet/live/plan.json

# Запись заблокирована без --apply; с --apply автоматически перечитывает GET и пишет ~/.bsu-cabinet/audit.jsonl
bsu-http post Teacher/PersonalPlanSaveTable --data-file payload.json --apply
```

## Безопасность

- Все локальные данные (`cookies.json`, `login`, `audit.jsonl`, `live/`) хранятся строго в `~/.bsu-cabinet/` (`chmod 600`/`700`), вне Git.
- Локальный системный прокси игнорируется по умолчанию (для включения прокси задай `BSU_USE_PROXY=1`).
