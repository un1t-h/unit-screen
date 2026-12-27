# Установка на Debian 13

Для работающей панели достаточно [команд смены режима](../README.md#установка-и-управление). Следующие шаги предназначены для установки с нуля на выделенную консоль. Выполняйте их по SSH из корня репозитория.

## 1. Проверьте конфигурацию

Панель займёт `tty1` вместо локального приглашения входа. Убедитесь, что у вас остаётся доступ по SSH, на `tty1` нет нужной сессии и файлы назначения свободны. Если на машине уже есть своя служба `console-stats.service`, предварительно сохраните её и её дополнительные настройки.

Полный режим рассчитан на 160 × 45 знакомест и более. При шрифте 10 × 20 это 1600 × 900 пикселей. На меньших консолях включается текстовая сводка. Вывод идёт на Linux VT, запуск графической сессии не нужен.

В обоих файлах [focus.py](../focus.py) и [unit-screen.py](../unit-screen.py) проверьте параметры вашей машины.

- `NIC` задаёт Ethernet-интерфейс. В этой конфигурации используется `enp7s0`.
- `SERVICES` содержит шесть служб systemd. Раскладка рассчитана на шесть строк.
- Панель ожидает системный раздел `/` и массив RAID1 на `/srv/files`. Для другой схемы дисков адаптируйте проверки в `snapshot()` и подписи в `render()`.
- Название сервера, модели CPU и GPU, количество потоков и подпись часов заданы в коде. GPU опрашивается через NVML по индексу 0, температура CPU через `coretemp`. При отсутствии датчиков отображается предупреждение.
- Часовой пояс панели задаёт переменная `TZ` в [console-stats.service](../systemd/console-stats.service). При смене пояса обновите и подпись часов в обоих режимах.

## 2. Проверьте сборку

На целевом сервере нужны Python 3, systemd, утилиты консоли и установленный драйвер NVIDIA с библиотекой `libnvidia-ml.so.1` для метрик GPU. Зависимостей из pip нет.

```sh
sudo apt install python3 kbd console-setup-linux util-linux coreutils
python3 -B -m unittest discover -s tests -v
mkdir -p build
python3 tools/build_font.py --output build/focus.psf
python3 focus.py --preview 100 30
```

Сборка читает шрифт `CyrSlav-TerminusBold20x10.psf.gz` из системного пакета и записывает отдельный файл с 92 дополнительными знаками. Базовый шрифт остаётся без изменений. Для текстового предпросмотра в SSH используется компактная раскладка, поскольку крупные цифры требуют специального шрифта.

## 3. Установите файлы

Проверьте, что имя `unit-screen` свободно либо уже принадлежит служебной учётной записи этой панели. Основной процесс работает без оболочки и не принимает ввод. Настройка консоли и шрифта выполняется при запуске службы с правами администратора.

```sh
sudo systemd-sysusers --inline 'u unit-screen - "UNIT-S console monitor" /nonexistent /usr/sbin/nologin'
sudo install -d -m 0755 /usr/local/lib/unit-screen-focus /etc/systemd/system/console-stats.service.d
sudo install -m 0644 unit-screen.py /usr/local/lib/unit-screen.py
sudo install -m 0644 focus.py build/focus.psf systemd/focus.conf /usr/local/lib/unit-screen-focus/
sudo install -m 0755 tools/unit-screen-style /usr/local/sbin/unit-screen-style
sudo install -m 0644 systemd/console-stats.service /etc/systemd/system/console-stats.service
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/console-stats.service
```

## 4. Включите вывод на монитор

Следующий шаг останавливает приглашение входа только на `tty1`. Служба запускается при загрузке, отключает гашение консоли и перезапускается при завершении процесса. Для зависшего процесса настроен watchdog на 30 секунд.

```sh
sudo systemctl mask --now getty@tty1.service
sudo systemctl enable console-stats.service
sudo /usr/local/sbin/unit-screen-style focus
systemctl is-enabled console-stats.service
systemctl status console-stats.service --no-pager
journalctl -u console-stats.service -n 25 --no-pager
```

## Обновление Focus

После проверки тестов для обновления только Python-кода достаточно двух команд. При изменении набора глифов пересоберите и установите также `focus.psf`.

```sh
sudo install -m 0644 focus.py /usr/local/lib/unit-screen-focus/focus.py
sudo systemctl restart console-stats.service
```

## Возврат к приглашению входа

Если до установки на первой консоли было обычное приглашение входа Debian, восстановите его по SSH.

```sh
sudo systemctl disable --now console-stats.service
sudo systemctl unmask getty@tty1.service
sudo systemctl enable --now getty@tty1.service
```

При остановке служба возвращает шрифт `Lat15-Fixed16`, использовавшийся на исходном сервере. При другом исходном шрифте укажите его в `ExecStopPost` перед установкой.
