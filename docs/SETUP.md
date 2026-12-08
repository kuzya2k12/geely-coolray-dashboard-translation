# Установка и запуск

В репозитории — только наш код и документация. Дампы прошивки, SDK, документация и инструменты производителя **не включены**
(авторское право). Ниже — что нужно и как запустить.

## 1. Зависимости

```powershell
pip install -r requirements.txt      # numpy + pillow
```

Python 3.9+. Ядро `geely_cluster/` (склейка NOR, каталог, RLA, контуры, RLAD, RLC) — на стандартной библиотеке;
`numpy` и `Pillow` нужны инструментам в `tools/` (PNG, GIF, быстрый поиск), а `numpy` — ещё и RLA-кодеру (`rla_encoder.py`) и тестам кодера.

## 2. Проверка без дампов

Тесты используют зашитые и синтетические данные — дампы не нужны:

```powershell
python tests/test_nor_merge_and_catalog.py    # склейка, RLA, каталог, контуры — 13 тестов
python tests/test_rlad_decoder.py             # RLAD (RGBA8888 и A8) — 8 тестов
```

## 3. Что нужно достать отдельно

| Что | Зачем | Где взять |
|-----|-------|-----------|
| Дампы NOR приборки (`*.bin`, 2×64 МБ) | входные данные | снять со своей приборки (программатор Dediprog/Elnec, чип S25HL512T, BGA-24, 3.0 В) |

Для основного конвейера нужны **только дампы**. Положите их в корень репозитория:

```
Coolray_25_Dash_U17.bin
Coolray_25_Dash_U18.bin
```

(или передайте пути параметрами `--u17` и `--u18`).

## 4. Основной конвейер

```powershell
python tools/build_catalog.py                  # -> output/catalog/
python tools/make_animations.py                # -> results/animations/
```

`build_catalog.py` за ~1,5 минуты: склеивает чипы по тетрадам, находит цепочки записей, декодирует растры в PNG,
разбирает блоки контуров и пишет `catalog.json`. Полезные ключи:

| Ключ | Что делает |
|---|---|
| `--out ПАПКА` | куда писать результат (по умолчанию `output/catalog`) |
| `--no-images` | только карта и контуры, без PNG (быстро) |
| `--save-logical` | сохранить склеенные 128 МБ в `out/logical_128M.bin` |
| `--workers N` | число процессов декодирования |

Как устроены склейка, каталог и форматы —
[NOR_NIBBLE_MERGE_AND_CATALOG.md](NOR_NIBBLE_MERGE_AND_CATALOG.md). Анимации — [ANIMATIONS.md](ANIMATIONS.md).

## 5. Свои эксперименты в Python

```python
from geely_cluster.nor_merge import merge_files
from geely_cluster.catalog import walk_chain
from geely_cluster.rla_decoder import decode_rla

memory = merge_files("Coolray_25_Dash_U17.bin", "Coolray_25_Dash_U18.bin")   # 128 МБ
records = walk_chain(memory, 0x300000)                                       # цепочка 1
record = records[0]
payload = memory[record.payload_offset:record.end_offset]
channels = decode_rla(payload, record.width, record.height, record.stream_channel_widths)
```

## 6. Сравнение двух языков

Если есть дамп тех же чипов на другом языке — склейте оба набора дампов и сравните **каталоги** (цепочки записей):
изменённые и добавленные записи — локализуемые ресурсы. Это самый надёжный путь для платформы A5 (вся приборка в
128 МБ, вся разница — в этих чипах).
