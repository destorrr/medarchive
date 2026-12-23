# Конфигурация площадки moodle (обезличенная)

Фактические файлы стенда `192.168.2.92` (23.12.2026), без паролей/ключей/токенов.
Пути `/home/manager/projects/medarchive-i11/...` и IP — как на площадке.

- `medarchive-i11.service` — user-unit приложения (uvicorn 127.0.0.1:8100).
- `medarchive-backup.service`, `medarchive-backup.timer` — hourly-бэкап (OnCalendar=hourly, Persistent=true).
- `medarchive-external-mount.service` — sshfs-монтирование тестового внешнего хранилища.
- `medarchive-backup-run.sh`, `external-mount.sh` — скрипты-обёртки (пути и параметры; секретов нет).
- `backup.env.example`, `medarchive.env.example` — шаблоны переменных окружения с плейсхолдерами.

Установка: файлы unit-ов — в `~/.config/systemd/user/` владельца manager (0600), после чего
`systemctl --user daemon-reload && systemctl --user enable --now medarchive-backup.timer medarchive-external-mount.service`.
Реальные `*.env` создаются той же схемой, что в шаблонах, права 0600; пароли — только на сервере.
