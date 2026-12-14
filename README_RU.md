# frs — Free-Redacted Stack

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs logo">
</p>

[English](README.md) | [中文](README_ZH.md)

Я собрал frs, потому что бесплатные ИИ-модели разбросаны по десятку
поставщиков, и каждому нужны свой аккаунт, свой ключ и свой адрес —
а каждый запрос рассказывает им, кто вы и с какой машины работаете.
frs заменяет всё это одним маленьким сервисом на вашей машине,
говорящим на протоколе OpenAI: направьте на него любой инструмент —
и получите целый парк бесплатных моделей с автообнаружением, честными
подписями (сколько контекста модель принимает на самом деле и умеет
ли она держать инструменты) и failover, который никогда не опускает
сессию в окно меньше того, с которого вы начали. Прежде чем что-то
уйдёт с машины, прокси обезличивает имя пользователя, домашние пути,
имя хоста и git-идентичность — детерминированно, чтобы upstream-кэш
продолжал работать.

Нативно на Linux, Windows и macOS; WSL2 проходит по Linux-пути
без изменений.

## Установка

Linux и macOS:

    curl -fsSL frs.cache-node.online | sh

Одна ссылка на две системы: скрипт ветвится по `uname -s` — Linux
получает systemd-стек, macOS — launchd-плисты и собственный
установщик (права администратора не нужны нигде). Установка крепится
к последнему проверенному тегу, а не к `main` - скомпрометированный
пуш в `main` ничего не устанавливает; `FRS_REF=main` следит за
веткой разработки.

Windows (PowerShell):

    irm frs.cache-node.online | iex

> [!IMPORTANT]
> После установки в списке провайдеров клиента появляется кастомный
> провайдер **Free-Redacted** — чтобы пользоваться frs, выбирайте модели
> из его ростера.

> [!CAUTION]
> Линия `gemini-web` несёт вашу идентичность: Google видит каждый
> запрос через неё. Ведите только то, что написали бы в веб-Gemini.

Ссылка распознаёт клиента: curl получает bash-скрипт, PowerShell —
Windows-установщик.

> [!TIP]
> Повторный запуск однострочника — это и есть обновление: сначала
> регрессионные гейты, предыдущая версия сохраняется для отката.

Полезные флаги установщика Linux/macOS: `--components
carrier,opencode,gsb`, `--clean`, `--agents hermes`, `--dry-run`.


## Что вы получаете

    Hermes/any OpenAI client ─▶ redact-proxy :8130   scrub + route by model id
         ├── /opencode   ─▶ opencode-free-bridge :20129 (anonymous, IP-keyed; Linux)
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133 (IDENTITY-BEARING)
         └── /<api-lane> ─▶ direct free APIs (keys in ~/.config/frs/.env)

Около 110 моделей на 17 линиях — OpenRouter, Kilo, NVIDIA NIM,
OVHcloud (без ключа и регистрации), Cerebras, Groq, Gemini API,
FreeInference и другие. Идентификаторы несут провенанс:
`glm-5.3-flash [freeinf] 1M AG-75` — линия, контекст кратко (замерен
пробой, снят у поставщика, закреплён вручную или консервативный
минимум) и опциональная оценка tool-calling. Большие выдачи
инструментов в истории сворачиваются в заглушку (самый свежий вывод
остаётся целиком) — на замеренной сессии запрос сжался со 115 КБ до
6,7 КБ. И перезапуск стека не обрезает ответ, который ещё пишется.

## Виджет-компаньон

[quwi](https://github.com/[NAME]/quwi) — виджет квот для KDE Plasma,
Quickshell, Waybar, GNOME Shell и Noctalia — показывает остатки квот
поставщиков, чьими линиями пользуется frs, прямо на панели рабочего
стола.

    curl -fsSL quwi.cache-node.online | sh

## Команды

    frs status | health          юниты и интеграции; поканальный smoke
    frs keys list|import         канонические ключи (~/.config/frs/.env, 0600)
    frs cookie [--manual]        захват gemini-web-сессии
    frs check                    обновляемость: по коммитам (не теги)
    frs update [--force]         установка через гейты с откатом
    frs uninstall [--purge-keys]
    frs agentic                  проба tool-calling

В Windows та же поверхность — `frsman.py` в папке стека (status,
health, check --json, update --force, uninstall). В macOS нотификатор
поднимает системное уведомление раз в 6 часов, когда компонент отстал
(безголовая сессия — маркерный файл).

## Предупреждения

> [!WARNING]
> `curl | sh` исполняет код из этого репозитория с правами вашего
> пользователя. Загрузка идёт по TLS к github.com, гейты прогоняются
> до активации — но это модель доверия, и мы говорим о ней прямо.

> [!NOTE]
> Мост opencode нативно работает только на Linux — его TLS-гейт
> отвергает Windows и macOS (замерено), на этих системах линия
> отсутствует. На VPN/туннель-хостах `opencode.ai` должен идти мимо
> туннеля, иначе линия мертва.

- Вердикт линии решает egress: свежий 403/401 на новой машине — это
  egress, пока не доказано иное. Бесплатные линии меняются без
  предупреждения — контракт это `frs health`.

## Состав репозитория

    install.sh   бутстрап: тянет дерево и выбирает Linux/macOS
    frs          CLI (Linux)
    stack/       carrier, шаблоны, smoke, гейты, пробы, оверлеи
    deploy/      установщики платформ (frs-win.ps1, frs-mac.sh) + планы

## Происхождение

Carrier и руководства по развёртыванию родились в
[the-pool](https://github.com/[NAME]/the-pool). Мост OpenCode —
[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)
(MIT) с вендорским оверлеем — исправления гейтов и объявленный
контекст, чего в upstream нет. Мост Gemini —
[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)
(MIT).  Собрано и поддерживается с
[Hermes Agent](https://github.com/NousResearch/hermes-agent) под
человеческим руководством.

## Лицензия

AGPL-3, унаследована от the-pool. Вендорский оверлей моста и бинарник
gsb — MIT (их апстримы).
