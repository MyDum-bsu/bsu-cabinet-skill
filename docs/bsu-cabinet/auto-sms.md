# Авто-SMS через `adb`

Обычный `bsu-auth login` не обращается к `adb`. Авто-SMS включается только при явном выборе ранее сопряжённого устройства:

```bash
bsu-auth login --sms adb --adb-serial <serial>
```

Поиск бинарника `adb`: `BSU_ADB` env → `PATH` → `~/.local/platform-tools/adb`.

## Диагностика после явного выбора

- `adb devices -l` — активные устройства; `adb -s <serial> get-state` должен вернуть `device`.
- При смене Wi-Fi-порта беспроводной отладки: `adb mdns services` → найти известный телефон с сервисом `_adb-tls-connect._tcp` → выполнить `adb connect <ip:port>`.
- Читаются только SMS с шаблоном `Vash kod vxoda v CabinetBSU: NNNN`, пришедшие после отправки `POST /Login`. Код не выводится в stdout/логи.
