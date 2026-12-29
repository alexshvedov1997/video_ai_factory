# Video AI Factory

Пет-проект автоматизированного производства коротких видео. Пользователь общается с Telegram-ботом, n8n управляет диалогом и последовательностью операций, а FastAPI worker работает с генеративными моделями, файлами, озвучкой и монтажом.

## Архитектура

```text
Telegram Bot
    │
    ▼
n8n + PostgreSQL (Docker)
    │ HTTP
    ▼
FastAPI worker (Docker, порт 8000)
    ├── OpenRouter: сценарий, промпты, проверка изображений, YouTube-метаданные
    ├── ComfyUI на хосте: изображения по референсу
    ├── Zvukogram: озвучка реплик
    └── FFmpeg: видео, музыка, субтитры
    │
    ▼
data/projects/{project_id}/output/script_vNNN/final.mp4
    │
    ▼
Готовое видео отправляется в Telegram
```

| Компонент | Назначение |
| --- | --- |
| Telegram | Ввод параметров, подтверждение сценария, получение результата |
| n8n | Маршрутизация сообщений, состояния диалога, вызовы API и цикл по кадрам |
| PostgreSQL | Данные и выполнения n8n |
| FastAPI | Основная логика конвейера и работа с файлами |
| OpenRouter | Текстовые и vision-модели |
| ComfyUI | Однопроходная генерация кадров по художественному референсу |
| Zvukogram | Генерация голосовых дорожек |
| FFmpeg | Объединение кадров, озвучки и фоновой музыки |

### Наглядная схема n8n

Полный workflow: от сообщения `/new` и сбора параметров до генерации кадров, монтажа, отправки видео и создания метаданных для YouTube.

![Полная схема n8n Telegram-видеофабрики](docs/images/n8n-workflow.png)

## Пример готового видео

[Смотреть результат работы конвейера на YouTube](https://youtu.be/kMqwIn1WXXs)

## Пользовательский сценарий

1. Пользователь отправляет боту `/new`.
2. Последовательно указывает тему, длительность и фоновую музыку. Загрузка изображения может оставаться в текущем n8n-workflow для совместимости, но worker больше не использует его как референс персонажа.
3. OpenRouter создаёт название, синопсис, кадры и текст озвучки: ориентир около 10 секунд на кадр (примерно 6 кадров в минуту) и ровно 2 предложения в сумме между закадровым текстом и репликами на кадр. Модель может немного адаптировать число кадров под историю. n8n отправляет сценарий на проверку.
4. Пользователь подтверждает сценарий. Ветка исправления сценария заложена отдельно.
5. Для каждого кадра worker:
   - создаёт `image_prompt` только по сценарию, без привязки к загруженному персонажу;
   - загружает в ComfyUI только референс художественного стиля;
   - генерирует кадр на distilled FLUX.2 Klein: 4 шага, CFG 1, пустой negative prompt;
   - останавливается на первом варианте, прошедшем vision-проверку;
   - после дефектов выполняет не более четырёх повторных генераций с исправленным промптом;
   - если все пять вариантов не прошли QC, выбирает лучший по оценке от 0 до 100 и числу дефектов.
6. После последнего кадра запускается монтаж. Уже готовые MP3 и изображения переиспользуются, поэтому повторный запуск не обязан повторять весь конвейер.
7. Worker озвучивает реплики, добавляет фоновую музыку с начала ролика, создаёт MP4 и SRT.
8. n8n отправляет видео в Telegram и запрашивает название, описание и теги для YouTube.

Созданные кандидаты сохраняются как `shot_NNN.attempt_01.png` — `shot_NNN.attempt_05.png`; после первого успеха поздние попытки отсутствуют. Выбранный кандидат копируется в `shot_NNN.png`, а его номер записывается в `selected_attempt`. Если ни один вариант не прошёл QC, лучший всё равно сохраняется со статусом `REVIEW_REQUIRED`. При недоступности vision QC используется доступный кадр со статусом `UNAVAILABLE`.

## Требования

- Docker Engine или Docker Desktop на macOS, Linux либо Windows;
- ComfyUI, доступный с хоста по адресу `http://127.0.0.1:8188`;
- модели ComfyUI, указанные в `.env`;
- Telegram-бот и credential в n8n;
- ключи OpenRouter и Zvukogram;
- публичный HTTPS webhook для Telegram при работе не только в локальном тесте.

Python и FFmpeg на хосте для Docker-запуска не нужны: они установлены в образ worker. Локальное окружение Python требуется только для разработки и запуска тестов.

## Настройка

Создайте `.env` на основе примера:

```bash
cp .env.example .env
```

Минимально заполните:

- `POSTGRES_PASSWORD` и `N8N_ENCRYPTION_KEY`;
- `OPENROUTER_API_KEY`;
- `ZVUKOGRAM_TOKEN` и `ZVUKOGRAM_EMAIL`;
- `WEBHOOK_URL`, если используется внешний webhook;
- `COMFYUI_HOST_OUTPUT_DIR` — **абсолютный путь** к каталогу output ComfyUI на хосте.

Персональный путь не зашит в проект: перед запуском укажите каталог своей установки ComfyUI:

```dotenv
# macOS или Linux
COMFYUI_HOST_OUTPUT_DIR=/absolute/path/to/ComfyUI/output

# Windows
# COMFYUI_HOST_OUTPUT_DIR=C:/absolute/path/to/ComfyUI/output
```

Если переменная не задана или пуста, Docker Compose остановится с понятной ошибкой вместо использования чужого локального пути. Внутрь контейнера каталог монтируется как `/mnt/comfyui-output`. Worker обращается к ComfyUI через `http://host.docker.internal:8188`; локальное значение `COMFYUI_BASE_URL=http://127.0.0.1:8188` внутри контейнера автоматически переопределяется.

Модели по умолчанию:

```dotenv
OPENROUTER_MODEL=deepseek/deepseek-v4-pro
OPENROUTER_IMAGE_PROMPT_MODEL=anthropic/claude-sonnet-5.5
OPENROUTER_VISION_MODEL=anthropic/claude-sonnet-5.5
```

Перед сменой vision-модели убедитесь, что она доступна в OpenRouter и принимает изображения. Модель сохраняется в метаданных QC, поэтому её смена корректно сбрасывает кэш проверки кадров.

Проверенный профиль изображений:

```dotenv
COMFYUI_MODEL=flux-2-klein-4b-fp8.safetensors
COMFYUI_CLIP_MODEL=qwen_3_4b.safetensors
COMFYUI_VAE_MODEL=full_encoder_small_decoder.safetensors
COMFYUI_STEPS=4
COMFYUI_CFG=1.0
COMFYUI_WIDTH=1360
COMFYUI_HEIGHT=768
COMFYUI_REFERENCE_MEGAPIXELS=1.0
IMAGE_QC_MAX_RETRIES=4
```

Worker не загружает пользовательский референс персонажа в ComfyUI. Содержание кадра определяется сценарием и текстовым промптом, а художественный референс отвечает только за акварельно-чернильную технику. Встроенный референс `worker/app/assets/watercolor_ink_style.png` содержит только лесной фон без людей и персонажей, чтобы модель не копировала их в неподходящие сцены. Файл включается в Docker-образ; при необходимости его можно заменить через `COMFYUI_STYLE_REFERENCE_PATH`, но замена также не должна содержать персонажей.

## Запуск в Docker

Из корня проекта:

```bash
docker compose up -d --build
docker compose ps
```

Проверки:

```bash
curl http://127.0.0.1:8000/health
docker compose exec n8n wget -qO- http://worker:8000/health
```

Адреса:

- n8n: http://127.0.0.1:5678/;
- FastAPI health: http://127.0.0.1:8000/health;
- OpenAPI: http://127.0.0.1:8000/docs.

Существующие HTTP Request-ноды n8n могут продолжать использовать `http://host.docker.internal:8000`. Поскольку n8n и worker находятся в одной Docker-сети, для новых нод предпочтительнее `http://worker:8000`.

После изменения кода worker:

```bash
docker compose up -d --build worker
```

Логи:

```bash
docker compose logs -f worker
docker compose logs -f n8n
```

Остановка:

```bash
# Только FastAPI
docker compose stop worker

# Все сервисы без удаления данных
docker compose down
```

Не используйте `docker compose down -v`, если нужно сохранить PostgreSQL и настройки n8n.

## Настройка n8n

1. Откройте n8n и добавьте Telegram credential с токеном BotFather.
2. Настройте Telegram Trigger и `WEBHOOK_URL` на публичный адрес n8n.
3. Проверьте, что HTTP Request-ноды обращаются к worker на порт `8000`.
4. Активируйте workflow и пройдите короткий happy path: `/new` → параметры → сценарий → approve → видео.

В `workflow/` хранится экспорт workflow. После изменения схемы в редакторе n8n экспортируйте актуальную версию повторно: сохранённый JSON может отставать от рабочего процесса.

## Данные проекта

```text
data/
├── library/
│   ├── styles/{style_id}/       # Загруженные референсы
│   └── music/{music_id}/        # Загруженная музыка
├── projects/{project_id}/
│   ├── project.json             # Текущее состояние проекта
│   ├── scripts/                 # Версии сценариев
│   ├── images/script_vNNN/      # Кадры, промпты, QC и повторные попытки
│   ├── audio/script_vNNN/       # Озвучка по кадрам
│   ├── output/script_vNNN/      # final.mp4, subtitles.srt, render.json
│   └── youtube/script_vNNN/     # Название, описание и теги
└── tmp/                         # Временные рабочие файлы
```

Каталог `data/` исключён из Git. Перед чистой демонстрационной установкой можно удалить сгенерированные проекты и временные файлы, сохранив библиотеку:

```bash
rm -rf data/projects/* data/tmp/*
```

## Разработка и тесты

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e "worker[dev]"
.venv/bin/pytest worker/tests
```

Проверка конфигурации Compose:

```bash
docker compose config --quiet
```

## Основные API-группы

- `/api/v1/projects` — проекты, параметры и активный диалог;
- `/api/v1/projects/{id}/assets/...` — стиль и музыка;
- `/api/v1/projects/{id}/script/...` — генерация и подтверждение сценария;
- `/api/v1/projects/{id}/shots/{n}/...` — промпты, изображения и озвучка;
- `/api/v1/projects/{id}/render` — полный монтаж;
- `/api/v1/projects/{id}/youtube/...` — метаданные для публикации.

Точные схемы запросов и ответов доступны в `/docs`.

## Диагностика

- **n8n получает connection refused:** проверьте `docker compose ps`, health worker и адрес `http://worker:8000`.
- **ComfyUI недоступен из worker:** убедитесь, что ComfyUI запущен на хосте и принимает соединения на порту `8188`.
- **Сгенерированный файл не найден:** проверьте `COMFYUI_HOST_OUTPUT_DIR` и примонтированный `/mnt/comfyui-output`.
- **QC возвращает 404:** выбранная vision-модель снята с обслуживания; выберите доступную модель с поддержкой image input.
- **Повторный запуск возвращает старый результат:** worker использует метаданные кэша. Изменение модели, профиля промпта, размера, числа шагов или референса вызывает повторную генерацию соответствующего этапа.
- **Нужно продолжить после сбоя:** повторите текущий HTTP-запрос n8n. Завершённые кадры, MP3 и монтаж будут переиспользованы при совпадении настроек.

## Безопасность

Секреты хранятся только в `.env` и credentials n8n. Файл `.env` исключён из Git и Docker build context. Не добавляйте токены в экспортируемые workflows, скриншоты или сообщения.
