# RTSP → HLS: буферизация и стена превью

[![CI](https://github.com/afanagr/element_camera/actions/workflows/ci.yml/badge.svg)](https://github.com/afanagr/element_camera/actions/workflows/ci.yml)

Внутренний сервис для мониторинга IP-камер: принимает RTSP через ffmpeg,
буферизирует в HLS (m3u8 + TS в tmpfs), раздаёт JPEG-превью раз в минуту,
показывает «стену» с сеткой превью и открывает поток в popup по клику.
Админка (Basic Auth) — добавление/удаление/рестарт камер и логи процессов.

> **Для внутренней сети, не для интернета.** Админка показывает RTSP-ссылки
> целиком, вместе с логином и паролем камеры (так задумано: сервис
> разворачивается в доверенном контуре). Если выставляете наружу —
> поставьте HTTPS-терминирующий прокси и ограничьте доступ к `/admin`
> и `/api/cameras`. `ADMIN_PASSWORD` задаётся только через `.env`,
> в репозиторий он не попадает.

## Быстрый старт

```bash
cp .env.example .env      # задайте ADMIN_PASSWORD (обязательно)
docker compose up -d --build
```

* стена: <http://localhost:8080/>
* админка: <http://localhost:8080/admin> — Basic Auth, **логин любой**, пароль = `ADMIN_PASSWORD`
  (браузер спросит один раз и запомнит для домена).

Логи: `docker compose logs -f app`.

## Как это работает

На каждую включённую камеру — **два** независимых ffmpeg-процесса
(`app/camera_manager.py`):

| процесс | команда (сокращённо) | результат |
|---|---|---|
| HLS | `ffmpeg -rtsp_transport tcp -i rtsp://… -c:v copy` (H.264) или `-c:v libx264 -preset veryfast -tune zerolatency` (H.265 и др.) `-an -f hls …` | `/var/hls/<id>/index.m3u8` + `seg_00001.ts …` |
| preview | `ffmpeg -skip_frame nokey -threads 1 -rtsp_transport tcp -i rtsp://… -vf scale=${PREVIEW_WIDTH:-640}:-2 -r 1/60 -q:v ${PREVIEW_QUALITY:-3} -update 1 -y …/preview.jpg` | один JPEG на камеру, перезапись |

* Оба процесса запускаются через `asyncio.create_subprocess_exec`, их stderr
  читается отдельной таской в кольцевой буфер (последние `LOG_LINES` строк).
* После падения — рестарт с backoff **5 → 15 → 60 → 300 с** (сброс, если процесс
  прожил больше минуты). Одновременных стартов не больше `START_CONCURRENCY` (3).
* Перед первым запуском — `ffprobe` (таймаут 10 с). Кодек пишется в БД и
  определяет, копировать поток или транскодировать.
* Watchdog (раз в 10 с): если HLS-сегменты не обновлялись > `HLS_STALE` (60 с) —
  процесс `terminate()`, через 5 с `kill()`; если превью не обновлялось
  > `PREVIEW_STALE` (120 с) — то же самое **и файл превью удаляется**.
* Раз в `CPU_LOG_INTERVAL` в лог пишется CPU на камеру (из `/proc/<pid>/stat`).
* Остановка контейнера: всем процессам `terminate()` → ожидание 5 с → `kill()`.

Статус `online` требует одновременно: живой HLS-процесс, свежий сегмент
(< 60 с) и свежее превью (< 120 с). Иначе `offline` — на стене плитка
перечёркивается красным, картинка убирается.

## Замеры (2 камеры Dahua 1080p, H.264, ~6.3 Мбит/с)

Снято на рабочей установке (`docker stats`, `/proc/<pid>/stat`):

| что | на камеру |
|---|---|
| HLS-процесс (`-c:v copy`) | **0.9–1.1 %** ядра, 40–60 МБ RSS |
| preview (`-skip_frame nokey -threads 1`) | **2.5–3.5 %** ядра, ~50 МБ RSS |
| tmpfs (`HLS_TIME=30 × HLS_LIST_SIZE=6`) | **~160 МБ** (6 сегментов × ~26 МБ) |
| ingress | ~6.3 Мбит/с |

Итого контейнер с двумя камерами: **~10 % одного ядра, ~390 МБ** (включая tmpfs).
До оптимизации превью было 20 % ядра и ~280 МБ на камеру — сейчас 3.5 % и 50 МБ.

**Проекция на 15 камер того же битрейта:**

* CPU ≈ 15 × 4.5 % ≈ **70 % одного ядра** (на 12-ядерном хосте — незаметно);
* RSS ≈ 15 × 110 МБ ≈ **1.6 ГБ**;
* tmpfs при `HLS_TIME=30` ≈ **2.4 ГБ — в 1g не влезет**. Для 10–15 камер
  поставьте `HLS_TIME=10` (окно 60 с, задержка 10–20 с): ~57 МБ на камеру,
  15 камер ≈ **850 МБ** — влезает в 1g с запасом;
* ingress ≈ 95 Мбит/с. Если канал узкий — берите **субпоток** камеры
  (Dahua: `subtype=1`), это в 3–5 раз меньше трафика и диска.

Приложение само предупреждает в логе, если tmpfs занят больше 85 %.

## HLS: окно, задержка, нагрузка

| `HLS_TIME` | `HLS_LIST_SIZE` | окно | задержка | когда использовать |
|---|---|---|---|---|
| 30 | **6** (по умолчанию) | 180 с | ~30–60 с | спокойный мониторинг |
| 30 | 3 | 90 с | ~30–45 с | быстрее показывать offline |
| 10 | 6 | 60 с | ~10–20 с | если камеры держат I-frame каждые 1–2 с |

Задержка HLS ≈ 2–3 сегмента. Меньше `HLS_TIME` — меньше задержка, но чаще
запросы и выше нагрузка на CPU (для `copy` почти не важно).

tmpfs: `15 камер × 6 сегментов × 30 с × ~0.25 МБ ≈ 675 МБ`. В `compose.yaml`
стоит `size=1g`. Формула: `камеры × LIST_SIZE × HLS_TIME × битрейт/8`.

**H.264** копируется (`-c:v copy`) — перекодирования нет;
ffmpeg сам вставляет `h264_mp4toannexb` при упаковке в MPEG-TS (проверено на
живом потоке). **H.265 и остальные** кодируются в H.264 (`libx264 veryfast`),
иначе браузер видео не покажет.

## Ограничения по CPU (важно для H.265)

Транскодинг — единственное место, где сервис ест CPU. `libx264 veryfast` на
современном CPU тянет примерно **4–6 потоков 1080p** H.265→H.264;
для 10–15 H.265-камер без GPU этого **не хватит**.

Поэтому:
* `TRANSCODE_MAX` (по умолчанию 4) — жёсткий лимит одновременных транскодов;
  камера сверх лимита получает статус offline с причиной
  «нет свободного слота транскодинга», а не молча съедает CPU;
* раз в `CPU_LOG_INTERVAL` в лог пишется `камера N: CPU X%`, при >90 % — warning;
* если H.265-камер много — используйте H.264-субпоток камеры (copy) или
  аппаратный транскод (VAAPI/NVENC) — это отдельная доработка.

## API

Публичные (без авторизации):

| метод | путь | что |
|---|---|---|
| GET | `/` | стена превью |
| GET | `/api/cameras/public` | `[{id, name, status, preview_updated_at}]`, без RTSP |
| GET | `/api/cameras/stream-status` | SSE, событие раз в 5 с с теми же данными |
| GET | `/api/cameras/{id}/status` | `{status, last_frame_at, restart_count, codec, last_error}` |
| GET | `/api/cameras/{id}/preview.jpg` | JPEG; 404, если файла нет или он старше `PREVIEW_MAX_AGE` |
| GET | `/hls/{id}/index.m3u8`, `/hls/{id}/seg_*.ts` | HLS |
| GET | `/healthz` | `{status, cameras, online}` |

Админские (Basic Auth):

| метод | путь | что |
|---|---|---|
| GET | `/admin` | страница админки |
| GET | `/api/cameras` | полный список: RTSP-URL целиком, `hls_url`, `preview_url` |
| POST | `/api/cameras` | `{name, rtsp_url}` — сначала ffprobe, при ошибке 400 |
| PATCH | `/api/cameras/{id}` | `{name?, rtsp_url?, enabled?}`; смена URL перезапускает процессы |
| DELETE | `/api/cameras/{id}` | остановить процессы, удалить HLS-каталог и запись |
| POST | `/api/cameras/{id}/restart` | принудительный рестарт |
| GET | `/api/cameras/{id}/logs` | `{hls: "...", preview: "..."}` — хвост stderr |

## Настройки (env)

| переменная | по умолчанию | смысл |
|---|---|---|
| `HTTP_PORT` | `8080` | порт на хосте |
| `ADMIN_PASSWORD` | — | **обязателен**, пароль Basic Auth |
| `PREVIEW_INTERVAL` | `60` | период кадра превью, с |
| `PREVIEW_MAX_AGE` | `120` | старше — 404 и статус offline |
| `PREVIEW_WIDTH` | `640` | ширина JPEG (для 4K-стены можно 960) |
| `PREVIEW_QUALITY` | `3` | качество JPEG: 2 лучше … 31 хуже |
| `HLS_TIME` | `30` | длина сегмента, с |
| `HLS_LIST_SIZE` | `6` | число сегментов в плейлисте |
| `TRANSCODE_MAX` | `4` | лимит одновременных транскодов |
| `LOG_LINES` | `200` | строк stderr на процесс |
| `START_CONCURRENCY` | `3` | одновременных стартов ffmpeg |
| `BACKOFF` | `5,15,60,300` | задержки рестарта, с |
| `HLS_STALE` | `60` | «сегмент устарел», с |
| `PREVIEW_STALE` | `120` | «превью устарело», с |
| `WATCHDOG_INTERVAL` | `10` | период watchdog, с |
| `CPU_LOG_INTERVAL` | `60` | период логирования CPU, с |
| `DB_PATH` | `data/cameras.db` | SQLite |
| `HLS_ROOT` | `/var/hls` | tmpfs с сегментами |
| `TZ` | `Europe/Moscow` | часовой пояс логов |

## Проверка без реальной камеры

```bash
make rtsp-stub     # MediaMTX + ffmpeg: тестовая картинка на rtsp://…:8554/test
```
В админке добавьте `rtsp://host.docker.internal:8554/test`
(в `compose.yaml` уже прописан `extra_hosts` для Linux).
Остановить источник: `make stub-down`.

Для «настоящей» проверки подойдёт любая IP-камера с H.264-субпотоком.

Или локально без Docker:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # рантайм + pytest/ruff/httpx
ADMIN_PASSWORD=secret HLS_ROOT=/tmp/hls DB_PATH=/tmp/test.db \
  .venv/bin/uvicorn app.main:create_app --factory --port 8000
```

Тесты: `.venv/bin/python -m pytest` (31 тест, без камер и без Docker),
линтер: `.venv/bin/ruff check app tests`.

## Обслуживание

* Бэкап: файл `data/cameras.db` (SQLite, WAL). Копировать целиком или через `.backup`.
* Смена пароля: поправить `ADMIN_PASSWORD` в `.env` и `docker compose up -d`.
* HLS-сегменты и превью живут только в памяти — после рестарта контейнера
  они создаются заново (30–60 с до первого сегмента).

## Структура

```
app/
  main.py            FastAPI: страницы, API, HLS/превью, Basic Auth
  camera_manager.py  процессы ffmpeg, watchdog, backoff, логи, CPU
  db.py              SQLite + CRUD
  models.py          доменная модель и Pydantic-схемы
  ffprobe.py         проверка потока
  config.py          настройки из env
  templates/         wall.html, admin.html
  static/            style.css, wall.js, admin.js, hls.light.min.js
tests/               pytest (без камер и без Docker)
Dockerfile, docker-compose.yml, requirements.txt, .env.example
```

## Отличия от ТЗ (осознанные)

* `uvicorn app.main:create_app --factory` вместо `app.main:app`: настройки
  читаются и валидируются при старте, и модуль можно импортировать в тестах без env.
* Превью 640 px и `-q:v 3` вместо 320 px: на стене FHD/4K плитка крупная,
  320 px выглядело мылом. Чётная высота (`-2`) нужна MJPEG.
* RTSP-URL в админке показывается **полностью**, вместе с паролем —
  по требованию заказчика (сервис внутренний, админка под паролем).
  На публичную стену и в `/api/cameras/public` ссылки не попадают.
* `tmpfs` 1g вместо 512m и `TRANSCODE_MAX`/CPU-логи — по вашим уточнениям.
* `-force_key_frames` при транскодинге, чтобы сегменты резались ровно по `HLS_TIME`.
* Контейнер работает от root: bind-mount `./data` создаётся Docker-ом от root,
  иначе SQLite не сможет писать. Если нужен non-root — замените bind-mount на
  named volume и добавьте `USER` в Dockerfile.


## Лицензия

MIT — см. [LICENSE](LICENSE).

CI (GitHub Actions) при каждом push/PR гоняет `ruff` и `pytest` на Python 3.12:
`.github/workflows/ci.yml`.

## Сторонние компоненты

* [hls.js](https://github.com/video-dev/hls.js) — Apache-2.0, вендорен в
  `app/static/hls.light.min.js` (чтобы контейнер работал без интернета).
