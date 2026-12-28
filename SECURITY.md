# Безопасность / Security Policy

[English below](#security-policy)

## Как сообщить об уязвимости

**Не публикуйте эксплуатируемые уязвимости в открытых Issues.**

Сообщите о проблеме приватно через вкладку **Security -> Report a vulnerability** (GitHub Security Advisories) в этом репозитории:
https://github.com/wyrtensi/wystore-library/security/advisories/new

Если приватное сообщение на GitHub недоступно, напишите в [Telegram-чат Wy Store](https://t.me/+_YytpJdDHgQ4OTYy) без технических деталей и попросите личный контакт для передачи отчёта. Для обращений правообладателей используйте [wystore.ru/faq/#rightsholders](https://wystore.ru/faq/#rightsholders).

Проект ведёт один мейнтейнер. Отчёты разбираются по мере получения; раскрытие согласованное — сначала исправление, затем публикация.

## Область действия

К политике безопасности `wyrtensi/wystore-library` относятся:

- целостность публикуемых наборов APK и split-APK (SHA-256, имя пакета, `versionCode`, комплектность варианта);
- проверка сертификатов подписи издателя и защита от несанкционированной смены ключа подписи;
- целостность публичных индексов `library/index.json`, `library/catalog.json` и релизных манифестов;
- безопасность автоматизации GitHub Actions, генераторов `wystore_library/` и исключение утечки секретов в публичные артефакты;
- безопасность патчей и сборки ZSTD дельта-обновлений.

## Вне области действия

- **Внутреннее поведение сторонних приложений.** Каталог проверяет подлинность подписи и целостность доставки оригинальных APK от издателя, но не аудирует исходный код сторонних приложений. Сообщайте об уязвимостях самих приложений их издателям.
- **Клиент Android-приложения Wy Store.** Уязвимости самого приложения Wy Store принимаются в [wyrtensi/wystore Security Policy](https://github.com/wyrtensi/wystore/blob/main/SECURITY.md).
- **Региональные ограничения сервисов** и политика доступа на стороне издателей приложений.

---

# Security Policy

## Reporting a vulnerability

**Do not open a public issue for exploitable vulnerabilities.**

Report vulnerabilities privately using GitHub Security Advisories (**Security -> Report a vulnerability**):
https://github.com/wyrtensi/wystore-library/security/advisories/new

If private GitHub reporting is unavailable, post a brief note without technical details in the [Wy Store Telegram chat](https://t.me/+_YytpJdDHgQ4OTYy) and request a direct contact. Rights holders seeking takedowns or corrections can use the click-to-reveal contact on [wystore.ru/en/faq/#rightsholders](https://wystore.ru/en/faq/#rightsholders).

This repository is maintained by a single maintainer. Reports are reviewed as soon as seen, and disclosure is coordinated after a fix is deployed.

## Scope

In scope for `wyrtensi/wystore-library`:

- integrity of published APK and split-APK sets (SHA-256 digests, package IDs, `versionCode`, variant completeness);
- publisher signing-certificate verification and key-rotation protections;
- integrity of public feeds (`library/index.json`, `library/catalog.json`) and release manifests;
- GitHub Actions workflow security, `wystore_library/` automation code, and secret isolation;
- ZSTD delta patch generation and verification.

## Out of scope

- **Behavior inside third-party apps.** The library verifies publisher signatures and delivery integrity of unmodified original APKs; vulnerabilities in a third-party app belong to its publisher.
- **Wy Store Android client bugs.** Report client vulnerabilities under [wyrtensi/wystore Security Policy](https://github.com/wyrtensi/wystore/blob/main/SECURITY.md).
- **Service-side regional restrictions** or account/licensing policies enforced by app publishers.
