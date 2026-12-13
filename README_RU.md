# frs — Free-Redacted Stack

Установщик и менеджер в одну команду для локального стека доступа к
бесплатным моделям: прокси-carrier с очисткой запросов и failover,
два моста-спутника и оценки «интеллекта» и умения работать с
инструментами по каждой модели.

[README in English](README.md) | [中文版](README_ZH.md)

Нативно на Linux и Windows; Windows-путь проверен от и до на
настоящей машине с Windows 11 (установка, обновление через гейты,
переживание перезагрузки). macOS получит отдельный скрипт в следующем
релизе; WSL2 проходит по Linux-пути без изменений (systemd внутри
дистрибутива, для моста проверено).

## Что это такое, простыми словами

Многие поставщики ИИ отдают хорошие модели бесплатно, но каждому
нужны свой аккаунт, свой API-ключ, свой адрес, и каждый запрос
рассказывает им, кто вы и с какой машины работаете.

frs заменяет всё это одной вещью: маленьким сервисом на вашей машине
с единственным OpenAI-совместимым URL. Направьте на него любой
инструмент — и получите целый парк бесплатных моделей: автообнаружение,
честные подписи (сколько контекста принимает модель, насколько хорошо
она держит инструменты) и автоматический failover, когда один
поставщик лёг или урезал вас по лимитам.

Failover учитывает контекст: запасной вариант никогда не предлагает
сессии окно меньше той, с которой вы начали. Временная ошибка
поставщика получает одну повторную попытку, затем запрос уходит на
живую линию. Большие выдачи инструментов в вашей истории сворачиваются
в короткую заглушку (самый свежий вывод остаётся целиком) — на
замеренной сессии это сжало запрос со 115 КБ до 6,7 КБ. И перезапуск
стека никогда не обрезает ответ, который ещё пишется.

Прежде чем что-то уйдёт с вашей машины, встроенный прокси её
обезличивает: имя пользователя, домашние пути, имя хоста, ядро,
IP-адреса и git-идентичность заменяются заглушками — детерминированно,
чтобы upstream-кэш продолжал работать. Две особые линии: одна анонимно
мостит бесплатный тариф OpenCode, другая гоняет веб-интерфейс Gemini
с настоящей Google-сессией. Вторая — откровенно не приватная, и frs
помечает это везде.

Итого: бесплатные модели, один endpoint, failover в комплекте, факты
о вашей машине остаются дома.

## Установка

    curl -fsSL https://frs.cache-node.online | sh

Windows (PowerShell):

    irm frs.cache-node.online | iex

Ссылка отдаёт нужный бутстрап по клиенту: curl получает bash-скрипт,
PowerShell — Windows-установщик (carrier и Gemini-мост нативно; мост
OpenCode работает под WSL2, где TLS-гейт проверен).

Windows-установщику не нужны права администратора. Он ищет Python
3.11+ в стандартных расположениях, раскладывает стек в
`%USERPROFILE%\.redact-proxy`, регистрирует две задачи планировщика,
которые стартуют при входе (carrier и Gemini-мост), и импортирует
ключи из легаси-env, если такое найдено. Повторный запуск однострочника
— это и есть обновление: сначала прогоняются регрессионные гейты,
предыдущая версия сохраняется в `.prev` для отката.

Аргументы, которые можно пробросить:

- `--components carrier,opencode,gsb` (спутники тянут за собой carrier)
- `--clean` — найти и вынести существующий стек перед установкой.
  Канонический env, состояние, журнал измерений и аккаунты gsb
  сохраняются через бэкапы, журнал возвращается сам после чистой
  установки.
- `--agents hermes` — интеграция dotenv агента через append-only блок
  с метками. Свои ключи агента не трогаются, файл бэкапится до
  первого касания.
- `--dry-run` — показать план, ничего не меняя.

`frs` без аргументов открывает интерактивное меню.

Протестировано на Debian 13 и Fedora 43 (полный стек, systemd), в
контейнерах Alpine 3.20 и Arch — там на чистых системах любая
недостающая зависимость, от curl до systemd, падает с внятным
сообщением, а не молча ломается; на Windows 11 24H2 проверены
установка, обновление через гейты, переживание перезагрузки, ростер
в 98 моделей.

## Что вы получаете

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Направьте любой OpenAI-совместимый клиент на `http://127.0.0.1:8130/v1`.
Парк: около 110 моделей на 17 линиях (OpenRouter, Kilo, NVIDIA NIM,
OVHcloud — без ключа и без регистрации — Cerebras, Groq, Gemini API,
FreeInference и другие). Идентификаторы моделей выглядят как
`glm-5.3-flash [freeinf] 1M AG-75`:
тег линии, контекст в краткой форме, опциональные оценки.

## Команды

    frs info                  usage guide + warnings
    frs install [--clean]     install components + agent integrations
    frs status                units, env, integrations
    frs health                endpoint checks + per-lane smoke suite
    frs keys list|add|remove  canonical env key management
    frs keys import [FILE]    import keys: no arg = scan generic env
                              locations (API-ish only). With FILE = all
    frs cookie                gemini-web session: the automatic sequence
                              (capture renewal/setup, temp bridge ext,
                              Downloads export, browser DBs, gsb sign-in).
                              frs cookie --manual is the guided fallback
                              that waits for correct input
    frs modify --port N       change carrier port
    frs agentic [--lane L]    AG: self-measured tool-calling probe
    frs aa --refresh          II: Artificial Analysis index fetch
    frs adopt                 register an existing manual deployment
    frs reinstall             uninstall (state kept) + install
    frs uninstall [--purge-keys]
    frs check                 updateability: carrier / opencode bridge / gsb
                              vs upstream, decided by commits (never tags or
                              time); a 6h timer notifies on drift
    frs update                apply updates to components whose policy is
                              "auto" (default: carrier only) — gated install
                              with compile + regression gates and rollback;
                              bridges default to notify-only because both
                              carry local deltas (gate filters, pinned
                              release). Flip per component in
                              ~/.config/frs/update-policy.json
    frs update --force       restage the carrier from origin regardless
                              of newness (repair path); other components
                              still follow their policy

### Управление в Windows

    python %USERPROFILE%\.redact-proxy\frsman.py status
                              задачи, эндпоинты, ростер с провенансом
                              контекста (та же схема, что у frs status)
    python %USERPROFILE%\.redact-proxy\frsman.py health
    python %USERPROFILE%\.redact-proxy\frsman.py check --json
                              обновляемость: коммит на origin против
                              установленного штампа, по компонентам
    python %USERPROFILE%\.redact-proxy\frsman.py update --force
    python %USERPROFILE%\.redact-proxy\frsman.py uninstall

Задача-нотификатор проверяет апстрим ежечасно и поднимает Windows-toast,
когда компонент отстал (если сессия безголовая, сообщение остаётся в
маркерном файле). Повторный запуск установочного однострочника всегда
безопасен: каждый своп защищён гейтами и откатом.

## Оценки

- **AG** — проба tool-calling с самоизмерением (4 проверки: выбор,
  точность аргументов, сдержанность, использование результата),
  прогоняется через carrier, поэтому меряет именно то, что вы
  получите: шлюзы, вырезающие `tools`, получают
  `tools_supported: false` и остаются без числа.
- **II** — Intelligence Index от Artificial Analysis, тянется при
  каждом обновлении, когда настроен `AA_API_KEY`. Авторство указывать
  обязательно по их условиям, линии без совпадения остаются без
  оценки.

Две оценки меряются разными методами и несопоставимы.

## Ключи и их раздача

Канонические ключи лежат в `~/.config/frs/.env` (0600). Раздача:
сгенерированные env.sh/env.fish для логин-шеллов и append-only блок
в dotenv каждого агента (ключи агента главнее; блок frs несёт только
то, чего у агента нет). Сам carrier читает канонический файл напрямую
(`REDACT_DOTENV`).

## Статус и план

Спроектировано, не всё отполировано. По порядку выхода:

- **Установщик для macOS**: отдельный `frs-mac.sh` (launchd-аналоги
  трёх юнитов). Основы: матрица в `deploy/PLATFORMS.md`, паттерн
  диспетчеризации доказан в семействе установщиков mark-dawn.
- **Линия AA Intelligence Index (`II-`)**: код готов, включается
  API-ключом, но Artificial Analysis пока отдаёт список моделей
  только подпискам Pro (замерено: 403). Ждём доступа с их стороны.
- **Интеграции агентов помимо hermes**: паттерн append-only блока
  ложится на любой каталог агента. Сегодня подключен только `hermes`.
- **Тег v1.0**: проставлен. `FRS_REF=v1.0.0` фиксирует проверенный
  Linux-релиз; установщики платформ выйдут как v1.1+ и не сдвинут эту
  фиксацию.

## Предупреждения

- Линия `gemini-web` **несёт вашу идентичность**: Google видит каждый
  запрос на ней. Ведите только то, что поставили бы в веб-Gemini.
- Вердикт линии решает egress: IP-ключи, токены с привязкой к IP,
  геоблоки. Свежий 403/401 на новой машине — это egress, пока не
  доказано иное.
- Линия opencode привязана к вашему **исходящему IP**: на хостах с
  VPN/туннелем `opencode.ai` должен идти мимо туннеля (маршрут DIRECT
  до catch-all), иначе разрешение мертво. `frs health` проверяет это
  дифференциально (трассировка opencode.ai против обычной).
- Бесплатные линии меняются без предупреждения, поэтому `frs health` —
  и есть контракт.
- Мост opencode несёт вендорский оверлей (исправления гейтов и
  объявленный контекст) с зафиксированной upstream-базой. Его три
  гейта (bun-тест, TLS-отпечаток, gate-drill) должны проходить.

## Состав репозитория

    install.sh   bootstrap: fetches the frs CLI from the pinned ref, execs it
    frs          the CLI (all commands above + interactive menu)
    stack/       runtime sources: carrier proxy, templates, smoke,
                 ordering regression, AG probe, AA fetch, management
                 skill, bridge overlay (vendored fixes, MANIFEST pin)
    deploy/      LEGACY deploy path + Windows reference scripts

## Происхождение

Этот стек появился не из ничего:

- **[kirijin/the-pool](https://github.com/kirijin/the-pool)**: здесь
  родились и выросли carrier (`redact-proxy`), руководства по
  развёртыванию, Windows-пруф и скиллы (декабрь 2026). frs — тот же
  стек в упакованном, установочном виде; лицензия AGPL-3 carrier
  унаследована оттуда.
- **[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)**
  (MIT), мост бесплатного тарифа OpenCode. frs вендорит локальный
  оверлей поверх него: исправления фильтра гейтов и объявленный
  контекст (в upstream этого нет). Базовый коммит оверлея зафиксирован
  в `stack/opencode-bridge-overlay/MANIFEST.md`.
- **[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)**
  (MIT), бинарник веб-моста Gemini, который frs устанавливает и
  обслуживает.
- **[Artificial Analysis](https://artificialanalysis.ai/)**: источник
  оценок Intelligence Index (`II-`). Их методология, их условия,
  авторство указывать обязательно.
- Cookie-Editor и паттерн
  *Export-cookie-JSON-for-Puppeteer* — путь импорта куки, который
  кормит линию gemini-web.
- Собрано и поддерживается с
  **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**
  (Nous Research): каждый аудит, тест и фикс в этом репозитории
  выполнены им под человеческим руководством.

## Лицензия

AGPL-3 — унаследована от the-pool, откуда вышел этот стек.
Вендорский оверлей моста и бинарник gsb — MIT (их апстримы).
