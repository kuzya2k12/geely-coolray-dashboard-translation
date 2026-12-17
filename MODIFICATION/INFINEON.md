# Infineon · инструменты графики и дизайна

Здесь собраны ссылки, выводы и план повторного использования. [Разбор команд и форматов](../FLASH/graphics/README.md#инструменты-infineon) остаётся рядом с проверенными данными. Исходники проекта находятся в FLASH и NOR. Исполняемые файлы поставщиков в Git не включены.

[Макет Qt и результаты проверки ResourceGenerator](qt/README.md) — 184 из 184 RLA-изображений совпали по пикселям.

## Рабочая цепочка

| Средство | Для чего применять | Ограничение |
|---|---|---|
| [Qt Design Studio и Drawing Basic](https://github.com/Infineon/mtb-t2g-example-graphics-drawing-basic) | Проектировать геометрию экрана, состояния и простые фигуры. Начать со скорости и полосы | Пример ориентирован на CYT4DN. Наличие QML в SDK не устанавливает технологию Geely |
| [Sample Drawing](https://github.com/Infineon/mtb-t2g-example-graphics-sample-drawing) | Градиенты и проверка цвета в светлом и тёмном режимах | Дизайн нужно воспроизвести своим проектом, импорт BIN не заявлен |
| [ModusToolbox](https://documentation.infineon.com/traveo/docs/mbn1762020371499) | Сборка и запуск собственных проектов на поддерживаемой плате | Требуются совместимый BSP, инструментарий и версия драйвера |
| [TRAVEO T2G Virtual Display Tool](https://softwaretools.infineon.com/tools/com.ifx.tb.tool.traveot2gvirtualdisplaytool) | Просмотр вывода демонстрационных проектов. В примерах указан Windows | В Drawing Basic нужна плата CYT4DN с подключением KitProg3 и FX3 по USB. Виртуальный дисплей сам по себе не эмулирует CPU и всю память |
| [Graphics Middleware](https://github.com/Infineon/tviic2d-gfx-mw/tree/34969ec8dcda85fc48adc96ce63cb21478d804a2) | Проверить A4/A8, RGBA, палитры, кривые Безье, заливку, композицию | Опубликованы заголовки и готовый драйвер. В перечне CYT3DLBBHS, точная совместимость с CYT3DLABHBQ1AESGS требует проверки |
| [ResourceGenerator и Bin2Text](https://github.com/Infineon/mtb-t2g-example-graphics-drawing-basic/tree/0d4281c26f56f04969a84bb33a2f72f3788fe068/tool/graphics/bin/windows) | Сравнить представление собственных PNG в A8, RLA и RLAD, изучить экспорт данных для C | Поля SDK и каталога отличаются. Значение 4 у каталога означает RLA, у констант драйвера — отсутствие сжатия |
| [Qt Quick Ultralite](https://doc.qt.io/QtForMCUs/qtul-overview.html) и [метрики производительности](https://doc.qt.io/QtForMCUs/qtul-performance-logging.html) | Кандидат для прототипа с измерением затрат приложения Qt | Показатели приложения Qt не измеряют штатную прошивку |

## Какие проекты открыть первыми

1. [Window Example](https://github.com/Infineon/mtb-t2g-example-graphics-windowexample/blob/f9ac0417c3a4bc9ea853f56b9d53b1e073cd8b05/gfx.c#L489-L509) — наиболее близкий пример для полосы оборотов. Изучить независимые поверхности, прозрачность и обновление окна.
2. [Matrix](https://github.com/Infineon/mtb-t2g-example-graphics-matrix) — геометрия, перенос и масштабирование. Сравнить обрезку полосы с растяжением, включая края и градиент.
3. [FIR](https://github.com/Infineon/mtb-t2g-example-graphics-fir) — фильтрация при масштабировании 56×56. Сверить числовые подписи и тонкие края на фоне обеих тем.

У этих трёх проектов в описании есть CYT3DL. Для сравнения с оборудованием рассмотреть [KIT_T2G_C-2D-4M_LITE](https://www.infineon.com/evaluation-board/KIT-T2G-C-2D-4M-LITE). Плата предназначена для проверки графических примитивов. Она не воспроизводит всю электронику автомобиля.

## Что уже можно использовать в репозитории

- [Декодирование RLA](../NOR/geely_cluster/rla_decoder.py), [кодирование RLA](../NOR/geely_cluster/rla_encoder.py), [палитры](../NOR/geely_cluster/palette_decoder.py) и [векторные контуры](../NOR/geely_cluster/vector_paths.py).
- [Анализатор](../FLASH/graphics/audit.py) и [шаблон сравнения](../FLASH/graphics/preview.html). Сгенерированный panel.html показывает исходные глифы и маски, поддерживает проверку переполнения и экспорт результатов.
- [Проверка интерфейса](../FLASH/graphics/check_preview.py) воспроизводит ошибки вывода в браузере.
- [Новая модель](lab.html) помогает проверить смену состояния и бюджет буферов. Она использует синтетические данные.

**Контрольный эксперимент.** Создать собственный тестовый экран с 16 уровнями прозрачности, короткой подписью «Ёж», длинным словом «Скорость» и полосой 0/50/100 %. Сравнить одинаковые кадры в браузере и поддерживаемом инструменте. Зафиксировать разрешение, формат пикселей, сглаживание, шаг строки, число буферов и объём памяти. Не распространять ресурсы демонстрационных проектов без проверки их лицензий.
