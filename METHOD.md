# Методология

Основа: [Stage-Gate](https://www.stage-gate.com/blog/the-stage-gate-model-an-overview/) Роберта Купера. Работа идёт этапами, после каждого порог: дальше или стоп. Порог считает `tools/plan.py status`, а не автор этапа.

| Этап | Скоупы | Методология | Порог |
|---|---|---|---|
| idea | ideas | Jobs to be Done; обратный расчёт из Discovery-Driven Planning (Макграт, Макмиллан) | нужной прибыли хватает доли рынка до 10% |
| research | market | расчёт рынка снизу и сверху; Commercial Due Diligence | оценки расходятся не больше чем вдвое; хватает доступных клиентов |
| research | competitors | Commercial Due Diligence: прямые конкуренты, замены, «ничего не делать» | входит в порог research |
| research | customers | Customer Development (Бланк), The Mom Test (Фицпатрик) | входит в порог research |
| research | go-to-market | Disciplined Entrepreneurship (Олет): кто платит, путь покупки, цена привлечения | входит в порог research |
| finance | finance | юнит-экономика, NPV, Монте-Карло, анализ чувствительности; поправка на оптимизм из Green Book | NPV в середине сценариев от нуля, LTV/CAC от 3, плюс до 36 месяцев, денег не больше лимита |
| audit | audit | проверка фактов по первоисточнику, premortem (Клейн) | каждый факт подтверждён |
| committee | committee | инвестиционный комитет: защитник и критик, голоса порознь | 3 голоса из 5 |

Пороги общие для любого бюджета и лежат в `config/rules.json`.

## Бюджет

Бюджет: отдельный файл `config/mandates/<имя>.json`, от одного доллара до миллиардов в любой валюте. План называет свой профиль в `idea.json`, поэтому новый бюджет не меняет решений по старым планам.

```json
{"title": "Фонд", "currency": "$", "geography": "США", "max_ask": 5000000000, "conditions": "Есть команда и лицензии"}
```

- `min_profit_year`: необязателен, если прибыль нужна не меньше суммы, на которую живут.
- `registration`: страна регистрации. От неё зависят налоги, взносы и доступные платёжные сервисы; `geography` говорит, где продаём.
- Профиль может заменить любое правило из `rules.json`. Для стройки или завода задай свои `horizon_months`, `max_break_even_months` и `max_payback_months`.

## Факты

Факт лежит в `plans/<slug>/claims/<скоуп>.json`:

```json
{"id": "rival-price", "text": "Цена конкурента", "quote": "plans start at 79 euros per month", "value": 79,
 "url": "https://…", "archive_url": "https://web.archive.org/web/…", "publisher": "Rival", "published": "2026-10"}
```

- `quote`: дословно со страницы, на языке источника, от 15 до 300 знаков. Число из `value` стоит в цитате.
- `scale`: множитель, если в цитате «36 million» (1000000) или «3 percent» (0.01).
- `published`: месяц публикации, а для живой страницы с ценой месяц, когда ты её открыл. Старше трёх лет: объясни в `why_old`.
- `critical: true` для факта, на котором держится решение. Ему нужен `confirmed_by`: факт другого издателя.
- Источник по силе: статистика и реестры, отчёты компаний, страницы цен, отраслевые союзы, пресса. Блоги и тексты без автора не годятся.
- Открой страницу и скопируй цитату. По памяти или по выдаче поиска факт не пишут.
- CI открывает страницу без браузера. Если сайт не отдаёт текст программе, дай `archive_url` или другой источник.
- Факта нет: пометь допущение `untested: true`. Это честно и видно на экране. Придуманный факт недопустим.

## Папка плана

`idea.json`, `market.json`, `competitors.json`, `customers.json`, `gtm.json`, `assumptions.json`, `risks.json`, `audit.json`, `committee.json`, `pitch.json` и `claims/`. Точная форма каждого файла: `tests/fixture.py`. `model.json` и `pitch.svg` пишет программа, руками их не правят.
