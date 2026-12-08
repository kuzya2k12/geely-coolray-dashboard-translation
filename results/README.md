# results — образцы результатов

Витрина того, что **реально извлечено из дампов** приборки Geely Coolray (SX11-A5) после склейки двух
NOR-чипов по тетрадам. Подробности — [../docs/NOR_NIBBLE_MERGE_AND_CATALOG.md](../docs/NOR_NIBBLE_MERGE_AND_CATALOG.md).

| Файл | Что это |
|---|---|
| `catalog_rla_0x00300000_1920x480.png` | Первая запись каталога — RLA 1920×480 |
| `catalog_small_resources_sample.png` | Выборка иконок и спрайтов цепочек 2–3 (RLA и несжатые) |
| [`font/`](font/) | Образцы шрифта: латиница (блок 13), иероглифы (блок 2), символы (блок 1); см. [../docs/VECTOR_FONT.md](../docs/VECTOR_FONT.md) |
| [`animations/`](animations/) | 12 проверенных GIF (частицы загрузки, автомобиль, свечение, шевроны, разметка); индекс — `animations.json`, разбор — [../docs/ANIMATIONS.md](../docs/ANIMATIONS.md) |
| [`state_sheets/`](state_sheets/) | контактные листы наборов состояний (двери/капот, тема день/ночь) — не анимации |
| [`gallery/`](gallery/) | иллюстративные контактные листы остальных ресурсов (сцены, объекты ADAS), не полный набор |
| [`icons/`](icons/) | контрольные лампы 96×96, стрелки навигации 40×40, набор 48×48 |

Воспроизвести:

```powershell
python tools/build_catalog.py        # PNG всех записей и атлас контуров -> output/catalog/
python tools/make_animations.py      # GIF -> results/animations/
```

Папка `output/` — временная, в git не входит; сюда вручную отобраны лучшие образцы.
