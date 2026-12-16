# GH-Bridge — мост Gaea ⇄ Houdini

[English](README.md) | **Русский**

Ноды Houdini, которые отправляют HeightField в **Gaea 3**, собирают проект Gaea через
`Gaea.Swarm.exe` (Gaea не открывается) и возвращают результат в Houdini: рельеф с
масками (Erosion2, Erosion, Wizard2, Thermal2, Dunes, Glaciation, Craggy, Fracture, Outcrops,
RockNoise, Rockscape) или цветовую карту
(Colorize).

```
HeightField ─▶ input_height.exr ─▶ Gaea: Import ─▶ Erosion2 / Dunes / Colorize ... ─▶ Export-ноды
Рельеф + маски / цвет ◀── output/output_*.exr ◀───────────────────────────────────────┘
```

Требования: **Houdini 19.5+** (Indie / FX / Core; Python 3.7+, Qt5 или Qt6),
**Gaea 3.0+** с `Gaea.Swarm.exe`, Windows. Последняя версия для Gaea 2.3 — тег
`v1.0.0`.

## Возможности

- **Одна кнопка**: Build (экспорт > Gaea > импорт), в фоне; **Build Chain** собирает
  по порядку все ноды-мосты выше, неизменённые берутся из кэша.
- **Ноды рельефа с масками**: Erosion2 / Erosion / Wizard2 — Terrain, Flow, Wear,
  Sediment; Thermal2 — Terrain, Wear, Deposits; Dunes — Terrain, Wear, Sand;
  Glaciation — Terrain, Flow, Wear; Craggy, Fracture, Outcrops, RockNoise, Rockscape —
  Terrain. Маски готовы для HeightField-нод. Результат ложится точно на входной
  HeightField (положение, размер, разрешение), в каком бы разрешении ни собирала Gaea.
- **Нода Colorize**: цветовая карта как текстурированный меш (или цвет точек) и как
  слои `color_r/g/b` HeightField. Параметры расположены как в панели Gaea и
  показываются только там, где их показывает Gaea. **Choose Palette...** открывает
  библиотеку палитр Gaea миниатюрами. Второй вход — **Texture Guide** (порт Tex
  Guide у Colorize): любая маска, например Sand из Dunes, Flow из Erosion или шум
  из Houdini.
- **Параметры ноды Gaea в Houdini**: меняете и пересобираете; сам проект Gaea не
  меняется (собирается копия).
- **Вход маски**: второй вход ограничивает, где работает Gaea (любая маска или геометрия).
- **Масштаб 1:1**, разрешение экспорта Full–1/4, сборка до 16K, кэш сборок.

## Установка

1. Сделайте модуль видимым для Houdini: добавьте в `houdini.env`
   (`<Документы>/houdiniXX.X/houdini.env`, у каждой версии Houdini свой)
   ```
   PYTHONPATH = "C:/path/to/BridgeHGH;$PYTHONPATH"
   ```
   или скопируйте `houdini_gaea_bridge.py` в `<Документы>/houdiniXX.X/scripts/python/`.
   После правки `houdini.env` перезапустите Houdini.
2. Соберите HDA из Python Shell в Houdini (повторяйте после обновлений):
   ```python
   exec(open(r"C:/path/to/BridgeHGH/build_gaea_bridge_hda.py").read())
   ```
   В меню Tab для SOP появятся двенадцать нод: **Gaea Erosion2 Bridge**, **Gaea Erosion
   Bridge**, **Gaea Wizard2 Bridge**, **Gaea Thermal2 Bridge**, **Gaea Craggy Bridge**,
   **Gaea Dunes Bridge**, **Gaea Glaciation Bridge**, **Gaea Fracture Bridge**,
   **Gaea Outcrops Bridge**, **Gaea RockNoise Bridge**, **Gaea Rockscape Bridge** и
   **Gaea Colorize Bridge**. Работают одинаково; каждая
   показывает параметры своей ноды Gaea (Craggy — ещё и своего Combine).

## Проект Gaea (один раз)

Проекты, сохранённые в Gaea 3. Нода `Import` (любой путь, мост сам его задаёт) → нода
→ Export-ноды с именами:

| Выход Gaea | Export-нода |
|------------|-------------|
| Erosion2 / Erosion / Wizard Out / Flow / Wear / Deposits | `output_height` / `output_flow` / `output_wear` / `output_sediment` |
| Thermal Out / Wear / Deposits (без Flow) | `output_height` / `output_wear` / `output_sediment` |
| Dunes Out / Wear / Sand | `output_height` / `output_wear` / `output_sand` |
| Craggy / Fracture / Outcrops / RockNoise / Rockscape → Combine (In ← Import рельефа, Input 2 ← Craggy, Mask ← Import маски) Out | `output_height` |
| Glaciation Out / Wear / Flow | `output_height` / `output_wear` / `output_flow` |
| Colorize Out | `output_colorize` |
| Порт Colorize Texture (Tex Guide) ← вторая нода `Import` | читает `<Bridge Dir>/input_mask.exr` (вход 2; без входа порт остаётся пустым) |
| Порт Mask / AreaMask ← вторая нода `Import` | читает `<Bridge Dir>/input_mask.exr` (вход 2) |
| Порт Thermal SedimentRemoval ← третья нода `Import` | читает `<Bridge Dir>/input_sediment_removal.exr` (вход 3) |

Примеры проектов лежат в `GaeaTerrain/`. Формат экспорта EXR. Мост собирает копию
проекта и сам задаёт в ней все пути (ноды Import, папки Export, формат EXR), так что
сохранённый проект не меняется и не обязан указывать на папку моста. Каждая нода-мост
работает в своей папке (по умолчанию `C:/Temp/gh_bridge/<имя ноды>`).

## Использование

1. Подключите HeightField (и, если нужно, маску) к ноде.
2. Вкладка **Paths**, один раз: **Gaea Exe** = `Gaea.Swarm.exe` из Gaea 3 (общий для
   всех нод-мостов). Каждая нода сама находит свой проект (`erosion2.terrain`,
   `erosion.terrain`, `wizard2.terrain`, `thermal2.terrain`, `craggy.terrain`,
   `dunes.terrain`, `glaciation.terrain`, `fracture.terrain`,
   `outcrops.terrain`, `rocknoise.terrain`, `rockscape.terrain`, `colorize.terrain`, иначе любой проект с этой нодой) в папке сцены
   или рядом с `houdini_gaea_bridge.py`, включая подпапки. **Gaea Project** задавайте,
   только чтобы выбрать конкретный файл. **Check Paths** показывает, что используется.
3. Нажмите **Build**. Если нод-мостов несколько подряд, нажмите **Build Chain** на
   последней.

Вкладки (на каждой одинаковый ряд Build | Build Chain | Cancel и Status):

- **Bridge** — разрешение экспорта и сборки (**Apply to Chain** копирует оба во все
  ноды-мосты выше), слой входной маски; *Gaea GUI Workflow* (Export / Open in Gaea /
  Import, Auto Import) для сборки в окне Gaea; **Clear Unused** удаляет папки нод,
  которых больше нет в сцене; **Clear All** удаляет все папки мостов (импорт
  очищается). Обе показывают список и спрашивают; удаляются только файлы моста.
- **Erosion** / **Wizard2** / **Thermal2** / **Craggy** / **Dunes** / **Glaciation** /
  **Fracture** / **Outcrops** / **RockNoise** / **Rockscape** / **Colorize** —
  *Use ... Template* открывает параметры ноды Gaea из проекта; **Read from Project**
  загружает их значения; *Auto Build on Change* пересобирает после каждой правки (нода
  заблокирована до импорта). Dunes: Emission и Removal неактивны, как в Gaea, —
  им нужны порты Emitter / Removal, которые мост оставляет пустыми. Glaciation и
  Colorize показывают каждый параметр только в тех режимах, где его показывает Gaea.
- **Палитра Colorize** — в режимах CLUT и Sat Maps: *Palette Id*, полоска превью и
  **Choose Palette...**: все палитры библиотеки Gaea
  (`<Gaea>/Resources/Color/Gradients.json`) миниатюрами, с фильтром по категории или
  номеру; клик выбирает палитру.
- **Gaea Layers** (ноды рельефа) — превью Show Mask, для каждой маски Normalize /
  Range / Gamma / Blur, Keep Input Resolution.
- **Color** (Colorize) — выход 1: HeightField полигонами с цветовой картой как
  текстурой (*Color Mode: Texture*, Principled Shader внутри ноды) или цветом точек
  (*Point Color*); *Mesh Resolution* ограничивает число полигонов по оси. Выход 2:
  HeightField со слоями `color_r` / `color_g` / `color_b`.

## Переход с v1 (Gaea 2.3)

- Откройте каждый свой проект один раз в Gaea 3 и сохраните.
- SuperColor и Tint в Gaea 3 убраны, их заменяет Colorize. Нода SuperColor bridge в
  старой сцене после пересборки становится Colorize bridge. Нажмите **Read from Project**.
- Пересоберите HDA (Установка, шаг 2).

## Тесты

```powershell
& "C:\Program Files\Side Effects Software\Houdini XX.X.XXX\bin\hython.exe" tests/test_bridge_logic.py
```

Обычный `python` запускает всё, кроме двух тестов, которым нужен `hou`.

## Ограничения

- Граф Gaea редактируется в Gaea; Houdini меняет только значения ноды.
- Формат `.terrain` не публичный API; новой версии Gaea может понадобиться обновление.
- Colorize: режим Gradient берёт градиент, сохранённый в проекте; порты Height и
  Custom пока не задаются из Houdini.

---

Проект не связан с QuadSpinner или SideFX. Gaea и Houdini — товарные знаки их
владельцев.
