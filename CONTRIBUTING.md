# Участие в проекте / Contributing to Wy Store Library

[English below](#contributing-to-wy-store-library)

Спасибо за интерес к **Wy Store Library** — открытому каталогу зарубежных Android-приложений для [Wy Store](https://github.com/wyrtensi/wystore).

## Запрос нового приложения

- Самый быстрый способ без аккаунта GitHub: [wystore.ru/feedback/?tab=app](https://wystore.ru/feedback/?tab=app)
- На GitHub: откройте форму [App request](https://github.com/wyrtensi/wystore-library/issues/new?template=app_request.yml) и укажите точный ID пакета (`com.example.app`) и ссылку на Google Play.
- Принимаются **только бесплатные** приложения из Google Play с оригинальными подписями издателей (платные приложения, модификации и обход DRM не добавляются).
- Запросы на добавление открытых репозиториев GitHub / F-Droid и баги самого клиента Wy Store направляйте в [wyrtensi/wystore](https://github.com/wyrtensi/wystore/issues).

## Сообщение о сломанном или устаревшем приложении

Используйте форму [Broken or outdated app](https://github.com/wyrtensi/wystore-library/issues/new?template=broken_app.yml): укажите ID пакета, версию Android, архитектуру устройства (ABI) и описание проблемы (отсутствующий вариант, ошибка установки, устаревшая версия, сломанные метаданные).

## Pull Requests (код, документация, `apps.json`)

1. Сделайте форк и создайте ветку от `main` с понятным названием задачи.
2. Запускайте тесты перед отправкой PR:
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **Не редактируйте вручную** блок между `<!-- APP_CATALOG:START -->` и `<!-- APP_CATALOG:END -->` в `README.md` — он генерируется автоматически модулем `wystore_library/readme.py`.
4. При изменении баннеров обновляйте источник и изображения через:
   ```bash
   python tools/render_banner.py
   ```
5. Никогда не добавляйте в коммиты токены, ключи, учётные данные или файлы из `.secrets/`.
6. Соблюдайте [Кодекс поведения](CODE_OF_CONDUCT.md).

---

# Contributing to Wy Store Library

Thank you for helping improve **Wy Store Library**, the open companion catalog of international Android apps for [Wy Store](https://github.com/wyrtensi/wystore).

## Requesting a new app

- Fastest route without a GitHub account: [wystore.ru/feedback/?tab=app](https://wystore.ru/feedback/?tab=app)
- On GitHub: open the [App request](https://github.com/wyrtensi/wystore-library/issues/new?template=app_request.yml) form with the exact Android package ID and Google Play URL.
- Only **free** Google Play apps with unmodified original publisher signatures are eligible (paid apps, cracked builds, and mods are not accepted).
- For GitHub Releases / F-Droid curation requests or Wy Store client bugs, open an issue in [wyrtensi/wystore](https://github.com/wyrtensi/wystore/issues).

## Reporting a broken or outdated app

Open the [Broken or outdated app](https://github.com/wyrtensi/wystore-library/issues/new?template=broken_app.yml) issue form with the package ID, Android version, device ABI, and what failed (missing variant, install failure, stale version, or metadata problem).

## Pull Requests (code, docs, `apps.json`)

1. Fork the repository and create a focused branch from `main`.
2. Run the full test suite before opening a PR:
   ```bash
   python -m unittest discover -s tests -v
   ```
3. **Do not manually edit** the auto-generated table between `<!-- APP_CATALOG:START -->` and `<!-- APP_CATALOG:END -->` in `README.md`; it is rendered by `wystore_library/readme.py`.
4. If updating brand banners, regenerate all outputs via:
   ```bash
   python tools/render_banner.py
   ```
5. Never commit secrets, tokens, account credentials, or anything from `.secrets/`.
6. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).
