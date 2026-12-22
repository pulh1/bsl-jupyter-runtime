# Поколения Worker. План реализации второго этапа

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Цель** — из готовых объявлений методов или ревизий общих модулей получить согласованный снимок Worker либо точный исход неуспешной публикации.

**Архитектура** — два статических пакета готовят тексты и карты. Домен выбирает полный состав и хранит поколения в одном каталоге сеанса. Приложение управляет попыткой, адаптеры работают с метаданными, EPF, ранее допущенным портом цели и владельцем точек.

**Стек** — Python ≥3.12, BSL, существующий LL(2) парсер, EPF, RDBG, uv, pytest. Новых зависимостей нет.

**Основание** — [архитектура пяти пакетов](../../architecture/2026-12-22-worker-generation.md), [спецификация второго этапа и W1–W22](../specs/2026-12-22-worker-generation-design.md) с дополнением о проектных и временных модулях. В части Worker этот план уточняет [черновик I3](2026-12-09-runtime-compiled-cell-integration-followup.md#L76). Исполнение из I1, I2 и I4 остаётся отдельным этапом.

## Границы и обязательные условия

- Из `compilation/cell` поступает только `MethodDecl`. При отсутствии объявлений обновление не запрашивают. Связывание инструкций, переменные сеанса, выбор MAIN/CAPTURE, продолжение, чтение стека и клиенты остаются у потребителей.
- [Два источника общих модулей](../specs/2026-12-22-worker-generation-design.md#источники-общих-модулей) сходятся в одном пакете загрузки. Проектная ревизия требует метаданных Designer или EDT. Новую реализацию можно опубликовать до обновления базы. Явный `TemporaryModule(name, text)` существует в сеансе без создания файлов. Если пакет содержит только временные модули, `source_root` необязателен.
- Данные проекта об используемых оригиналах соответствуют работающей базе. Рост каталога и появление временного имени не требуют повторного анализа остальных модулей. Пропущенный XML существующего модуля не исправляется задним числом.
- Имя метода ищется по `name.casefold()`. Готовый текст сравнивается целиком по `executable.text`. Карты живут в снимке. Дельта нужна только модулю ноутбука. Новое поколение самодостаточно. У каждого его модуля собственный экземпляр.
- Единственный писатель и один арбитр после bootstrap. Действия выполняются по предоставленному `SessionPort`, без дополнительного чтения событий и повторного допуска. Потеря ответа не подтверждает отказ, завершение или потерю цели. Запрещён слепой повтор.
- Инвариант проверяет его владелец. Внутренние результаты получают через настоящих производителей. На внешних границах проверяют пути, входы API, контейнеры и квитанции. Сырые исходники, локаторы и ответы не попадают в стандартный вывод или отчёты.
- Перед изменениями прочитать [корневые правила](../../../AGENTS.md), [runtime](../../../src/onec_runtime/AGENTS.md), [BSL](../../../src/onec_runtime/bsl/AGENTS.md), [исполнение](../../../src/onec_runtime/execution/AGENTS.md) и [тесты](../../../tests/AGENTS.md). Изменять правила зависимостей вместе с тестами владельца. Удалённые модули компилятора и адаптеры совместимости с ними не восстанавливать.

## Что показало ревью

| Риск | Решение и место проверки |
|---|---|
| [Смена активной ссылки](../../../src/onec_runtime/worker_universe.py#L2385) теряет объект старого корня вне кадра | Сохранить сам корень на цели, проверить идентичность и состояние G2 после G4. Задачи 10, 12 |
| [Срок жизни регистрации](../../../src/onec_runtime/worker_universe.py#L2702) длиннее срока жизни корня | До завершения точной цели сохранить подтверждённую регистрацию даже при нуле владельцев корня. Задачи 9, 12 |
| Старые владельцы хранят несколько изменяемых копий состава | Только `WorkerCatalog` подтверждает публикацию и выдаёт удержания. Задачи 5, 13 |
| Последующая загрузка способна вернуть карту исходной публикации | Обе операции подготовки используют актуальные привязки из снимка. Задачи 4, 5, 14 |
| [Существующая проекция](../../../src/onec_runtime/bsl/full_ast_worker_projection.py#L186) теряет форму обращения | В задачах 1 и 2 различить `М.F()` и `М().F()` до объединения по имени. Внутренняя функция `М()` не затеняет общий модуль `М` |

## Фокус проверки

1. Смена регистра и более длинная Unicode-строка перед методом меняют смещения. Срезы восстанавливают точную исходную ревизию. Задачи 3, 4.
2. Пока готовился кандидат, сменилась только карта. Версия снимка отклоняет устаревшую отправку даже при том же G. Задачи 5, 8.
3. Частично принята партия регистраций. Успешная часть сохраняется, неопределённая часть блокирует зависимые действия. Задачи 8, 9.
4. Переключение подтверждено, локальная фиксация точек сорвалась. Каталог хранит новый корень и закрывает выдачу до сверки. Задачи 8, 11.
5. Запоздалая квитанция удаления относится к другой цели или другому корню. Она не освобождает текущий объект. Задачи 10, 12.

---

## Исходное состояние и порядок

При проверке `e6cea4a` команда `uv run --no-sync python -m pytest tests/unit --collect-only -q` собрала 2171 тест и завершилась со 171 ошибкой сбора. Среди причин удалённые `bsl.source_maps`, `semantic_lowering`, прежние диагностические типы. Старые `worker_universe`, `worker_epf`, `execution.arbiter` и `session` уже не импортируются целиком. Это исходное состояние ветки. Не скрывать его пропусками тестов.

Сначала выполнять задачи 1–5. Задачи 6 и 7 используют готовые статические результаты. Задача 8 определяет протокол, задачи 9–12 подключают реальные адаптеры и освобождение. Задачи 13–14 проверяют собранный путь. Каждый коммит ограничен файлами своей задачи. Перед коммитом выполнять `git diff --check` и смотреть `git diff --cached --stat`. При создании пакета сразу добавлять пустой `__init__.py` в том же коммите.

| Где находится код относительно `src/onec_runtime` | За что отвечает | Откуда переносить алгоритмы |
|---|---|---|
| `bsl/compilation/module/` | Синтаксические факты, области видимости, зависимость, генерация BSL | `bsl/full_ast_worker_projection.py`, `bsl/worker_projection_model.py`, `bsl/worker_dependency_resolver.py`, `bsl/module_universe.py` |
| `bsl/compilation/assembly/` | Неизменяемые размещения и координаты | `server_worker.py`, `execution/worker_activation.py` |
| `domain/worker/` | Полный состав, снимки, переходы публикации и удержания | `worker_universe.py` |
| `application/worker/` | Подготовка, порты, протокол и сверка | `execution/worker_module_lifecycle.py`, `execution/worker_activation.py` |
| `infrastructure/worker/` | Метаданные, упаковка, квитанции, хранение корней и регистраций | `bsl/module_catalog.py`, `worker_epf.py`, `worker_stage_protocol.py`, `worker_universe.py` |
| `execution/` и `worker_breakpoints.py` | Сборка зависимостей, связь с владельцами порта и точек | `execution/post_bootstrap.py`, `execution/worker_mutation.py`, `execution/worker_breakpoint_workspace.py` |

Ниже пути от корня репозитория. Новые файлы создавать при первом упоминании, существующие изменять. Для ограничения коммита перечислить только файлы задачи в `git add -- <пути>`, проверить индекс и выполнить `git commit -m "<сообщение>" -- <пути>`. Типы результатов вводятся в задаче, которая их создаёт. В тестах использовать короткие синтетические исходники. `tests/unit/worker_cases.py` содержит только фабрики исходников и вызовы реальных производителей. Модель цели для проверок находится в `tests/unit/worker_target.py`. Производственный код их не импортирует.

### Задача 1. Проекция серверного модуля · W3, W15

**Файлы** `src/onec_runtime/bsl/compilation/module/syntax.py`, `src/onec_runtime/bsl/compilation/module/preprocessor.py`, `src/onec_runtime/bsl/worker_preprocessor.py`, `src/onec_runtime/bsl/full_ast_worker_projection.py`, `src/onec_runtime/bsl/AGENTS.md`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_module_syntax.py`, `tests/unit/test_bsl_architecture.py`, `tests/unit/test_bsl_runtime_import_closure.py`, `tests/unit/test_bsl_worker_preprocessor.py`, `tests/unit/test_bsl_full_ast_worker_projection.py`.

**Интерфейсы** `syntax.py` принимает `OriginalSource`. `parse_module(source: OriginalSource) -> ModuleSyntax` возвращает оригинал, области, упорядоченные вхождения с ролью и диапазоном, позиции вставок. `candidate_names(syntax: ModuleSyntax) -> tuple[str, ...]` даёт уникальные имена для запроса. Профиль этапа фиксирован на сервере.

- [ ] 1. В `worker_cases.py` создать `module(name: str, text: str, revision: int = 1) -> OriginalSource` с `SourceUnitKind.MODULE` и `source_sha256`. В `test_root_call_and_value_survive_projection` скомбинировать внутреннюю функцию М, `М.F()` и `М().F()` в одном выражении. Проверить `assert roles == ('value', 'call')` и исходные диапазоны обоих М. В `test_effective_server_branch` исключить клиентскую ветвь, сохранить позиции после CRLF и вложенных директив.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_module_syntax.py tests/unit/test_bsl_architecture.py tests/unit/test_bsl_runtime_import_closure.py tests/unit/test_bsl_worker_preprocessor.py tests/unit/test_bsl_full_ast_worker_projection.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `test_bsl_architecture.py` разрешить `compilation.module` импорты внутри пакета, из `language` и `source`. Закрепить это в `bsl/AGENTS.md`. В чистом процессе исключить загрузку runtime, файлового каталога и профилировщика при импорте пакета.
- [ ] 4. Перенести выбор серверных токенов из `worker_preprocessor.py` в `preprocessor.py`, обновить действующие импорты и тесты при переносе. Применять имеющиеся `tokenize`, `PythonParserTarget` и `ModuleSyntaxIndex`. Сохранить абсолютные координаты полного входа.
- [ ] 5. В `syntax.py` переносить алгоритм обхода из `full_ast_worker_projection.py` без `PhaseRecorder`. До группировки использовать `Access.from_node`, `root_is_call`, `direct_assignment`. Отдельно посещать аргументы и индексы. Не включать имена членов в список корней. Диагностике синтаксиса оставить координаты оригинала.
- [ ] 6. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 7. Зафиксировать изменения этой задачи коммитом `feat(bsl): preserve access roles in server module projection`.

### Задача 2. Зависимости и генерация одного модуля · W3, W5, W14, W15

**Файлы** `src/onec_runtime/bsl/compilation/module/semantics.py`, `src/onec_runtime/bsl/compilation/module/emission.py`, `src/onec_runtime/bsl/compilation/module/compiled_module.py`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_module_compilation.py`, `tests/unit/test_worker_module_syntax.py`, `tests/unit/test_bsl_architecture.py`.

**Интерфейсы** В `compiled_module.py` тип `ModuleInfo(name: str, scope: str)` описывает доступный серверный модуль. `compile_module(syntax: ModuleSyntax, available: tuple[ModuleInfo, ...]) -> CompiledModule | ModuleDiagnostic`. Результат `CompiledModule(source, executable, exports, dependencies)` содержит `OriginalSource`, `MappedSource`, имена экспортов и `Dependency(name, field)`. Ошибка `ModuleDiagnostic(code, source_ref, span)`.

- [ ] 1. В `test_module_alias_is_local_to_using_method` из W14 проверить одно поле, одно присваивание, два авторских среза и метод с параметром `Скидки` без вставки. В `test_same_name_roles` ожидать `assert dependencies == expected` для `М.F()`, `М().F()`, обеих форм с результатами `('М',)`, `()`, `('М',)`. Проверить, что добавление одноимённой функции сохраняет зависимость `М.F()`, а параметр `М` её исключает. Для смешанного случая проверить одну привязку и оба исходных выражения. В `test_module_scope_and_collisions` проверить диагностируемые позиции, самоссылку, локалы, запись и защищённые имена. Сохранить адресный отказ на динамический `Выполнить` в общем модуле.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_module_compilation.py tests/unit/test_worker_module_syntax.py tests/unit/test_bsl_architecture.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `semantics.py` отделить локальные переменные модуля, параметры, явные объявления и непосредственные присваивания от чтений. Перенести правила известных глобальных имён и недопустимой записи из `worker_dependency_resolver.py`. В `semantics.py` перенести необходимые константы из `bsl/platform_globals.py` без обратного импорта старого резолвера. Для подтверждённого имени модуля сохранить отказ при прямой записи, свободная запись в новое имя даёт неявный локал. Определять прямой вызов по `root_is_call`. Исключить имена внутренних методов из перечня имён, затеняющих значения. Из [старого теста](../../../tests/unit/test_bsl_worker_dependency_resolver.py#L107) перенести проверку глобального свойства отдельно от W15. Для обращения через переменную приоритет имеет её лексическая область. Зависимость в области модуля даёт `module_scope_dependency` на фактическом имени.
- [ ] 4. В `emission.py` сохранить алгоритм `dependency_export_name` из `module_universe.py` и порядок вставок. Служебное поле `__OnecDependency_` плюс первые 12 шестнадцатеричных символов SHA-256 от UTF-8 имени после `casefold()`. При конфликте с авторским или другим служебным именем выдать адресную диагностику. Не экспортировать поле как пользовательский метод.
- [ ] 5. Сгенерировать объявления до инициализации и присваивания до авторских инструкций. Использовать `SourceTransformBuilder.copy`, `synthetic` с якорями и `derive` для нормализации CRLF и CR до LF. Сохранить позиции директив и окончания комментариев. Получить карту непосредственно к оригиналу. В тесте разобрать сгенерированный модуль поставляемым парсером.
- [ ] 6. В `compiled_module.py` закрепить неизменяемые результаты. Разместить `compile_module` в `emission.py`, а `resolve_names(syntax, available)` с локальным решением о зависимостях в `semantics.py`. Разрешение завершается здесь. Не передавать AST, предыдущее решение о локальных именах или номер каталога в публикуемый состав.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(bsl): compile common modules with logical dependency fields`.

### Задача 3. Компоновка и координаты · W1, W2, W16, W17

**Файлы** `src/onec_runtime/bsl/compilation/assembly/layout.py`, `src/onec_runtime/bsl/compilation/assembly/coordinates.py`, `src/onec_runtime/bsl/AGENTS.md`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_assembly.py`, `tests/unit/test_bsl_architecture.py`, `tests/unit/test_bsl_runtime_import_closure.py`, `tests/unit/test_bsl_source_coordinates.py`.

**Интерфейсы** `assemble_notebook(methods: tuple[MethodDecl, ...], header: str, separator: str) -> NotebookLayout`. `NotebookLayout(text, placements)`, `Placement(start, method)`. `project_method(placement: Placement, span: SourceSpan) -> ProjectionResult` принимает срез внутри размещения в координатах Worker. `project_layout(layout, span) -> tuple[Contribution, ...]`, где `Contribution` хранит исходник и результат проекции для участка метода либо служебный участок без исходника. Для общего модуля без новых вставок достаточно `CompiledModule.executable`.

- [ ] 1. Добавить `cell(text: str, unit: str, revision: int) -> tuple[MethodDecl, ...]` через `BslCompiler.compile`. В `test_layout_preserves_method_slices` проверить `assert layout.text[p.start:p.start + len(m.executable.text)] == m.executable.text` для двух заголовков, кириллицы, символа вне BMP, CRLF и CR. В `test_longer_first_method_moves_second` удлинить F. Проверить новое начало G и неизменный результат проекции в оригинал. В обоих случаях взять G из той же ревизии.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_assembly.py tests/unit/test_bsl_architecture.py tests/unit/test_bsl_runtime_import_closure.py tests/unit/test_bsl_source_coordinates.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `layout.py` собирать текст с LF из готовых фрагментов. Измерять смещение в кодовых точках перед вставкой каждого метода. Не дописывать завершающий текст после измерения, кроме учтённых разделителей. Пустой набор методов не требует создания EPF ноутбука.
- [ ] 4. В `coordinates.py` переводить пересечение с размещением в локальный полуинтервал вычитанием `start`, затем применять `executable.source_map.project`. В `project_layout` для диапазона, задевающего разные методы или служебный заголовок, вернуть отдельные вклады и источник каждого. В `test_mixed_layout_span` проверить два оригинала и служебный промежуток, без выбора одного «ближайшего» метода.
- [ ] 5. Разрешить `compilation.assembly` зависимости от готовых результатов `compilation.cell.compiled_cell`, `compilation.module.compiled_module` и `source`. Проверить запрет импорта парсера, состояния сеанса и упаковщика в компоновщик.
- [ ] 6. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 7. Зафиксировать изменения этой задачи коммитом `feat(bsl): lay out notebook methods and project worker coordinates`.

### Задача 4. Полный состав и дельта методов · W1, W4, W5, W17–W19, W22

**Файлы** `src/onec_runtime/domain/worker/composition.py`, `src/onec_runtime/domain/worker/methods.py`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_composition.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** `MethodDelta(added, replaced, bindings)` содержит добавления, замены и актуальные объявления в порядке компоновки. `merge_methods(current: tuple[MethodDecl, ...], incoming: tuple[MethodDecl, ...]) -> MethodDelta`. `SelectedModule(compiled: CompiledModule, origin: ModuleOrigin)` хранит происхождение `project` или `temporary`. `compose(methods: tuple[MethodDecl, ...], modules: tuple[SelectedModule, ...]) -> WorkerComposition` возвращает полный набор методов, модулей, экспортов и `DependencyTarget(source, field, name, kind)`.

- [ ] 1. В `test_replace_only_incoming_methods` с A@1 и B@2 из §3.1 проверить `assert names == ('F', 'g', 'H')` и ревизии. Повтор A@1 возвращает F и G, сохраняет H. В `test_wiring_is_order_independent` сравнить графы при обратном порядке модулей, цикле и ссылке на себя. В `test_missing_export_does_not_split_receiver` проверить одну связь М при наличии только F. В `test_mixed_module_cycle` проверить одинаковые связи в обеих очередностях проектного А и временного Б, включая ссылку Б на самого себя. `test_origin_change_rejected` исключает неявную смену происхождения в обе стороны.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_composition.py tests/unit/test_worker_dependencies.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `methods.py` индексировать опубликованные объявления по `casefold()`. Сравнить точный исполняемый текст, включая заголовок. Совпадение хеша само по себе недостаточно. Замена сохраняет позицию, дополнение идёт в конец, отсутствие имени во входе ничего не удаляет. При равенстве текста сохранять новую привязку без добавления в дельту.
- [ ] 4. В `composition.py` совместить модули по каноническому имени и отклонить смену происхождения. Для каждой зависимости выбирать `overloaded` при наличии реализации в составе Worker, в том числе для нового проектного и временного модуля. `original` применим только к зависимости от конфигурации без выбранной реализации. Экспорты различать по прямому имени метода либо паре модуль/метод. Обеспечить стабильный порядок полного графа, не перепроверять экспорты компилятора.
- [ ] 5. В `test_worker_dependencies.py` использовать `tests/unit/bsl_imports.py` и проверять импорты новых слоёв и отсутствие циклов по образцу `test_bsl_architecture.py`, включая локальные и типовые импорты. Для домена разрешить только его пакет, результаты компиляции и `bsl.source`. По именам импорта разрешить из `compilation/cell` только `MethodDecl`. Исключить доступ к целой ячейке, полям сеанса, внешним портам и файловой системе.
- [ ] 6. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 7. Зафиксировать изменения этой задачи коммитом `feat(worker): select complete compositions and compute method changes`.

### Задача 5. Каталог, снимки и переходы · W7–W9, W11, W16, W18

**Файлы** `src/onec_runtime/domain/worker/catalog.py`, `src/onec_runtime/domain/worker/generation.py`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_catalog.py`, `tests/unit/test_worker_composition.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** `WorkerCatalog(session_id: UUID)` предоставляет `snapshot() -> WorkerSnapshot`, `plan_methods(snapshot, declarations) -> MethodDelta`, `plan_modules(snapshot, replacements) -> WorkerComposition`, `rebind(version, delta) -> WorkerSnapshot`. `WorkerSnapshot(version, generation, bindings)` хранит необязательное поколение и привязки методов. `snapshot.bindings` — кортеж актуальных `MethodDecl` в порядке размещений. `WorkerGeneration(number, composition, layout, root_key, manifest_id, target_id, registrations)` хранит подтверждённые факты без EPF или RDBG.

- [ ] 1. `test_same_generation_two_views` удерживает A@1, принимает A@2, ожидает `assert before.generation is after.generation` и `assert before.version < after.version`. В `test_stale_after_rebind` оба плана от старой версии отклоняются до эффекта. В `test_empty_before_first_publication` ожидаются пустой состав и отсутствие поколения. `test_one_open_attempt` отклоняет одновременное начало и чужое подтверждение. `test_retention_is_per_snapshot` снимает два удержания одной версии по отдельности.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_catalog.py tests/unit/test_worker_composition.py tests/unit/test_worker_dependencies.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `generation.py` сделать факты неизменяемыми. В `catalog.py` строить новые составы через `compose` задачи 4. При пустой дельте `rebind` сверяет исходную версию и принимает новые привязки одной операцией. При идентичной привязке допустим возврат того же снимка. Дальнейшие `plan_methods` и `plan_modules` читают `snapshot.bindings`, а исходный манифест не меняют. Для W16 проецировать смещения размещений через актуальные `snapshot.bindings`, включая повторную привязку без смены корня.
- [ ] 4. В `catalog.py` ввести `begin(attempt_id: UUID, snapshot_version: int, target: UUID) -> int` с резервированием номера, `confirm(attempt_id, confirmation: Confirmation) -> None`, `reject(attempt_id) -> None`, `finish(attempt_id) -> WorkerSnapshot`. `Confirmation` несёт состав, размещения и подтверждённые идентификаторы поколения. После подтверждения и до `finish` фактический корень известен, выдача ещё закрыта. При отклонении до переключения дождаться восстановления. Открытая попытка блокирует новое изменение и выдачу, снаружи доступен `status()` без физических локаторов.
- [ ] 5. Реализовать `retain(snapshot: WorkerSnapshot | None = None) -> Pin`, `plan_release(pin: Pin) -> ReleasePlan`, `commit_release(plan: ReleasePlan) -> None`. Уникальный pin адресует снимок своего каталога. Для произвольного старого снимка без живой ссылки новое удержание недоступно. В плане освобождения фиксировать версию удержаний и остающиеся размещения. Пока план исполняется, удержания не менять. Различать текущую ссылку API и независимые удержания. Из `begin` предоставлять через `retains_previous(attempt_id) -> bool` решение о сохранении прежнего корня.
- [ ] 6. Проверить, что отказ не расходует старые привязки, номер отклонённой попытки не переиспользуется, чтение уже выданного снимка возможно и при неопределённости, а чужой или повторно снятый pin не меняет состояние.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(worker): own publication and snapshot lifetimes in one catalog`.

### Задача 6. Проектные и временные модули · W3, W4, W19–W22

**Файлы** `src/onec_runtime/application/worker/preparation.py`, `src/onec_runtime/application/worker/inputs.py`, `src/onec_runtime/application/worker/metadata.py`, `src/onec_runtime/domain/worker/metadata.py`, `src/onec_runtime/infrastructure/worker/metadata.py`, `src/onec_runtime/bsl/module_catalog.py`, `src/onec_runtime/domain/worker/catalog.py`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_preparation.py`, `tests/unit/test_worker_metadata.py`, `tests/unit/test_worker_dependencies.py`, `tests/unit/test_bsl_module_catalog_lazy.py`.

**Интерфейсы** В `inputs.py` определить неизменяемый `TemporaryModule(name: str, text: str)` со скрытым в стандартном представлении текстом. `ModuleInput = OriginalSource | TemporaryModule`. `MetadataPort.read(path: str) -> OriginalSource` и `resolve(candidates, required, temporary) -> MetadataSnapshot` принимают путь или три кортежа имён. `required` содержит только проектные модули. `temporary` нужен адаптеру для обнаружения занятых имён, в снимок метаданных он не входит.

`prepare_modules(snapshot: WorkerSnapshot, sources: tuple[ModuleInput, ...], metadata: MetadataPort | None, catalog: WorkerCatalog, revisions: RevisionSource) -> WorkerComposition`. `RevisionSource.next(name: str) -> int` выдаёт уникальную ревизию в сеансе. `PreparationError` передаёт безопасный код и исходную диагностику при наличии.

- [ ] 1. `test_lazy_discovery` стартует с пустого снимка и XML А, Б, В, Г из временного каталога. При А → Б запросить Б до его перегрузки. При Б@2 → В, Г проверить `assert analyzed == ['Б']` и сохранение объектов А и В. `test_metadata_compatibility` отклоняет смену профиля, меньшую ревизию, иной состав при равной ревизии и исчезновение или изменение прежнего описания. Проверить одинаковый текст М@3 и М@4 при разных источниках. В `test_project_before_database_update` проверить оба формата проекта с новым серверным модулем и ошибку при пропущенном описании. В `test_temporary_without_source_root` передать `metadata=None`, проверить отсутствие файлового ввода и вывода, корректные исходник и карту. В `test_explicit_module_origins` проверить опечатку в обычной загрузке, глобальный или клиентский модуль, регистровые дубликаты, занятое имя и ошибку чтения описания.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_preparation.py tests/unit/test_worker_metadata.py tests/unit/test_worker_dependencies.py tests/unit/test_bsl_module_catalog_lazy.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `infrastructure/worker/metadata.py` использовать `ConfigurationSourceLayout` и `SessionCommonModuleCatalog` через адаптер. Проверять безопасный путь, описание `.xml` или `.mdo` и серверную доступность проектного модуля. Для проверки временных имён учитывать также имена, отфильтрованные по области. Не считать сбой чтения отсутствием имени. Каталог на внешней границе заново проверяет запрошенные пути и занятость имён до фильтрации области. Проверить смену или удаление уже прочитанного описания, появление XML и занятость имени клиентским модулем на реальных временных файлах. Остальные описания заново не читать.
- [ ] 4. В `application/worker/preparation.py` различать вид элемента по типу. У проектного входа использовать готовый `OriginalSource` вида `MODULE` или `TEST_MODULE`. Отсутствие проектного каталога при таком входе даёт отказ. Для временного входа использовать `SourceRef(MODULE, name, revisions.next(name), source_sha256(text))` и `OriginalSource`. На общей границе проверять непустой пакет, идентификаторы, защищённые имена и повторы по `casefold()`. Источник без метаданных автоматически временным не становится.
- [ ] 5. До разрешения имён сформировать полный набор выбранных имён из снимка и пакета. Для новых и изменённых текстов вызвать `parse_module`. При наличии проекта одним запросом получить факты о запрошенных именах, проверить обязательные проектные и конфликты временных имён. `WorkerCatalog.accept_metadata(snapshot: MetadataSnapshot) -> None` проверяет совместимость проектных фактов. Тип `MetadataSnapshot(profile, revision, modules)` хранить в `domain/worker/metadata.py`, порт — в `application/worker/metadata.py`.
- [ ] 6. Для одной подготовки объединить доступные серверные `ModuleInfo` проекта с именами экземпляров полного состава, включая временные. Без проекта использовать только явно объявленные модули. Не записывать временные имена в каталог метаданных. Вызвать `compile_module` только для новых и изменённых текстов. Для новой ревизии с тем же текстом сохранить геометрию и дать ей свой оригинал. Передать `SelectedModule` в `plan_modules`. При отказе кандидат не оставляет новых имён в активном составе.
- [ ] 7. В правилах импортов разрешить приложению домен и публичные результаты и операции BSL, инфраструктуре контракты приложения и необходимые типы. Не допускать импортов конкретных адаптеров из приложения.
- [ ] 8. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 9. Зафиксировать изменения этой задачи коммитом `feat(worker): prepare project and temporary modules together`.

### Задача 7. Служебный код, точная упаковка и кеш · W2, W6, W17

**Файлы** `src/onec_runtime/infrastructure/worker/notebook.py`, `src/onec_runtime/infrastructure/worker/epf.py`, `src/onec_runtime/application/worker/artifacts.py`, `src/onec_runtime/worker_epf.py`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_epf_roundtrip.py`, `tests/unit/test_worker_notebook_support.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** `notebook_header() -> str` возвращает служебный текст для `assemble_notebook`. Передавать один LF как разделитель методов. `PackPort.pack(text: str) -> PackedEpf` с полями `payload: bytes`, `sha256: str`. В `artifacts.py` определить `PublicationArtifacts(layout, modules)` и запись модуля с именем, оригиналом или размещениями, текстом и `PackedEpf`. `build_artifacts(snapshot, composition, packer: PackPort, header: str) -> PublicationArtifacts` связывает размещение и локальные карты с логическими модулями и байтами на время попытки.

- [ ] 1. `test_epf_roundtrip` проводит исходники с CR, CRLF, LF, не-ASCII и пустыми строками через настоящую сборку и чтение. Проверить `assert read_worker_source(epf.payload) == layout.text`. `test_corrupt_container` повреждает поток. `test_support_once` проверяет наличие одного определения каждого используемого помощника, отсутствие служебных экспортов среди пользовательских, неизменные срезы методов.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_epf_roundtrip.py tests/unit/test_worker_notebook_support.py tests/unit/test_worker_dependencies.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `notebook.py` сформировать единый пролог EPF по [именам эмиттера](../../../src/onec_runtime/bsl/compilation/cell/emission.py#L35) и [договору окружения](2026-12-09-runtime-compiled-cell-integration-followup.md#L58). Объявления и определения для `__Jupyter1C_Переменные`, `__Jupyter1C_ГлобальныйКонтекст`, `__Jupyter1C_ПолучитьКорень`, `__Jupyter1C_ПолучитьПолучатель`, `__Jupyter1C_Сообщить` входят в измеряемый текст один раз. Получателей берут из переданного окружения. Подключение живых значений остаётся у исполнения. Проверить разбор полного текста с методами на все пять имён.
- [ ] 4. Выделить из `worker_epf.py` в `infrastructure/worker/epf.py` сборку и чтение потоков через `epf_container.py` и `worker_epf_template.py` без импортов удалённых карт. Для нового пути вход уже нормализован. Не нормализовать повторно и не дописывать LF. Обратное чтение проверяет логическое равенство и структуру контейнера. Отдельно проверить повреждённый модуль при сохранении имён потоков.
- [ ] 5. Кешировать проверенные байты по точному итоговому тексту в пределах одного формата и шаблона упаковки. Кеш не возвращает исходник или поколение. В `artifacts.py` связать байты с текущим результатом компиляции. При первой загрузке только общих модулей пропустить EPF ноутбука. При двух правках методов выполнить одну компоновку. Карту сдвинутого G измерить заново.
- [ ] 6. Проверить, что явная загрузка М@4 с текстом М@3 создаёт новую привязку к оригиналу без упаковки, а другой шаблон упаковки даёт промах кеша.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(worker): package exact worker text and preserve revision-specific maps`.

### Задача 8. Протокол публикации и сверка · W7, W8, W10, W12

**Файлы** `src/onec_runtime/application/worker/ports.py`, `src/onec_runtime/application/worker/publication.py`, `src/onec_runtime/application/worker/reconciliation.py`, `tests/unit/worker_target.py`.

**Тесты** `tests/unit/test_worker_publication.py`, `tests/unit/test_worker_reconciliation.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** `publish(snapshot, composition, artifacts, *, target: PublicationPort, points: PointsPort, catalog: WorkerCatalog, policy) -> PublicationResult`. `PublicationResult(status, snapshot, attempt_id, diagnostic)` различает `unchanged`, `confirmed`, `rejected`, `unknown` и `points_pending`. Снимок выдаётся при первых двух исходах. До начала попытки `attempt_id` отсутствует. `reconcile(attempt_id: UUID, evidence: Evidence) -> PublicationResult` относится к одной открытой попытке. Состояние попытки хранит экземпляр приложения сеанса.

- [ ] 1. В `worker_target.py` завести управляемую цель со списком действий и фактическими объектами корней. В `test_order` проверить `assert events == ['stage_batch', 'prepare_root', 'points', 'swap_root', 'commit_points']` для одной партии. В `test_each_phase_outcome` параметризовать доказанный отказ, потерю ответа и позднюю квитанцию каждого шага. Проверить отсутствие второго вызова при неопределённости.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_publication.py tests/unit/test_worker_reconciliation.py tests/unit/test_worker_dependencies.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `ports.py` определить `Evidence(action, attempt_id, target_id, outcome, facts)` и статусы `confirmed`, `rejected`, `unknown`. Для каждого действия у `facts` свой тип — квитанция партии, подготовленный корень, подтверждение смены, квитанция удаления или состояние установки. Неопределённость хранит ссылку на исходный вызов. В том же файле описать `PublicationPort` с `target_id: UUID`, `plan(attempt_id, generation, previous_root, composition, artifacts) -> TargetPlan` для локального формирования манифеста и списка недостающих партий. `TargetPlan` даёт приложению идентификатор манифеста и число партий. Методы `stage_batch(plan, index)`, `prepare_root(plan)`, `swap_root(prepared, retain_previous: bool)`, `discard_root(prepared)`, `release_root(root, operation_id)` возвращают `Evidence` о конкретном действии. `PointsPort` предоставляет `prepare(views, policy)`, `install(plan)`, `commit(plan)`, `restore(plan)`. Сырые ответы разбирает адаптер.
- [ ] 4. До первого эффекта сверить версию снимка, допуск цели и версию рабочего пространства у владельца. Создать UUID попытки, зарезервировать номер через `begin`, вызвать `target.plan`. При локальном отказе после резервирования закрыть попытку без отправки. Привязать попытку и ожидаемое действие к вызову до отправки. Не удерживать блокировку каталога в ожидании ответа.
- [ ] 5. Выполнить последовательность §5. При нуле партий сразу перейти к подготовке корня. При подтверждении переключения вызвать `confirm`, затем зафиксировать точки и вызвать `finish`. Если окончательная фиксация точек сорвалась, сохранить подтверждение и блокировать выдачу до сверки. При отказе до переключения восстановить установки и убрать подготовленный корень, затем завершить отказ. Отдельно проверить, что инициализация при `prepare_root` могла дать эффект и не повторяется.
- [ ] 6. В `reconciliation.py` возобновлять только незавершённый переход по фактам той же попытки и цели. При потере ответа оставить владельцу точный незавершённый вызов. Отсоединение ожидающего потребителя и тайм-аут не закрывают попытку. Отказ восстановления и потерю ответа при восстановлении различать. Проверить несовпадение цели, поколения, манифеста и предыдущего корня, а также поздний ответ после подтверждённого завершения цели.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(worker): reconcile publication by attempt and confirmed effects`.

### Задача 9. Регистрации и ограниченные партии · W6, W8, W19

**Файлы** `src/onec_runtime/infrastructure/worker/registrations.py`, `src/onec_runtime/infrastructure/worker/stage.py`, `src/onec_runtime/infrastructure/worker/literals.py`, `src/onec_runtime/worker_stage_protocol.py`, `src/onec_runtime/experiment.py`, `tests/unit/worker_target.py`.

**Тесты** `tests/unit/test_worker_registration_adapter.py`, `tests/unit/test_worker_stage_protocol.py`.

**Интерфейсы** `RegistrationStore(target_id: UUID)` ведёт только физические записи. `missing(artifacts: PublicationArtifacts) -> tuple[WorkerStageBatch, ...]`, `record(outcome: WorkerStageBatchOutcome) -> None`. В `stage.py` хранить физические партии внутри адаптера по идентификатору попытки. Вызов порта с индексом выбирает соответствующую партию. `StageAdapter.stage_batch(batch: WorkerStageBatch) -> Evidence` использует предоставленную функцию `invoke(instruction: str) -> object` и контекст конкретной попытки.

- [ ] 1. `test_batch_boundaries` получает 0, 1, 10 и 11 отсутствующих регистраций, проверяет `assert sizes == [10, 1]` для последнего случая. `test_partial_stage_receipt` проверяет принятую часть, доказанный отказ и неизвестный остаток. `test_reuse_on_same_target_only` сверяет реальный состав партии после смены цели и возврата к прежним байтам.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_registration_adapter.py tests/unit/test_worker_stage_protocol.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. Сохранить существующие `WorkerStageEntry`, `build_worker_stage_batches`, схему версии 2 и `parse_worker_stage_batch_outcome` в `worker_stage_protocol.py`. Выделить чистое экранирование `bsl_string_literal(value: str) -> str` из `experiment.py` в `literals.py` и направить оба вызова к одному владельцу. Изолировать кодек от старых импортов диагностики. Не дублировать формат в приложении.
- [ ] 4. В `registrations.py` перенести правила `registration_name` и подтверждённой записи из `worker_universe.py`. Сокращённое имя служит для поиска. Сравнить полный идентификатор при совпадении короткого имени и остановить публикацию на конфликте. Для повторного использования нужны та же инкарнация цели, канонический модуль, полный идентификатор артефакта, валидный локатор и подтверждение. Запретить повторное использование регистрации при доказанной ошибке компиляции во время создания экземпляра.
- [ ] 5. В `stage.py` сопоставлять квитанцию с попыткой, порядком и числом партий, точными элементами и целью. Лимиты прежнего протокола — 10 записей, 128 КиБ ответа, по 4096 кодовых точек для URL и диагностики. Дубликаты, обрыв и подмену проверять на внешней границе. Не повторять неопределённую отправку.
- [ ] 6. Проверить ошибку в середине партии. Сохранить достоверные регистрации и обязательства по фактически созданным ресурсам. Весь кандидат не становится активным при частичном успехе. Публикация с нулём партий всё равно создаёт новый корень при явной загрузке.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(worker): correlate stage receipts and reuse target registrations`.

### Задача 10. Корни на стороне 1С · W4, W5, W8, W9, W12, W20, W22

**Файлы** `src/onec_runtime/infrastructure/worker/roots.py`, `src/onec_runtime/infrastructure/worker/receipts.py`, `src/onec_runtime/infrastructure/worker/target.py`, `tests/unit/worker_target.py`.

**Тесты** `tests/unit/test_worker_roots.py`, `tests/unit/test_worker_root_receipts.py`, `tests/unit/test_worker_publication.py`.

**Интерфейсы** `TargetAdapter` в `target.py` реализует `PublicationPort` из задачи 8 с `StageAdapter` и `RegistrationStore`. `build_prepare(manifest, attempt_id, previous_root) -> str`, `build_swap(prepared, retain_previous: bool) -> str`, `build_discard(prepared) -> str`, `build_release(root, operation_id: UUID) -> str`. В `receipts.py` функция `decode(action, expected, raw: object) -> Evidence` проверяет внешнюю квитанцию.

- [ ] 1. В `test_create_all_then_wire` проверить порядок создания и привязки для цикла и ссылки на себя. В `test_hold_without_execution_frame` сохранить маркер в G2 и проверить `assert target.retained[g2.key] is original` после G3 и G4. В `test_initializer_once` после инициализации отклонить переключение. Для `test_wrong_receipt` варьировать транзакцию, манифест, оба ключа и поколение. В `test_temporary_name_conflict_at_target` имя занято в базе при отсутствии локального каталога. Ожидать отказ до первой инициализации. В `test_project_module_without_original` обращаться к экземпляру кандидата без поиска одноимённого оригинала.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_roots.py tests/unit/test_worker_root_receipts.py tests/unit/test_worker_publication.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `target.py` реализовать `plan` из задачи 8. Учитывать происхождение каждого общего модуля в запечатанном составе и при вычислении идентификатора манифеста. Не включать его в ключ байтов EPF. Сохранить детерминированный порядок сериализации, фактические регистрации, экспорты и связи. Из `registrations.missing` получить недостающие партии.
- [ ] 4. В `roots.py` перенести генерацию инструкций из `worker_universe.py`. В одном `prepare_root` до создания экземпляров проверить конфликт временных имён с модулями базы, затем создать все экземпляры и установить связи. Ссылки `overloaded` берутся из созданных объектов. Только `original` требует разрешения на стороне конфигурации. Ошибка подключения не допускает переключения. Пустой список партий не отменяет `prepare_root`.
- [ ] 5. В `swap_root` проверить идентичность подготовленного и ожидаемого текущего корня. Если сохраняется прежний корень, положить сам объект в служебное соответствие `__OnecWorkerRetainedRoots` контекста цели по `RootKey` перед сменой `RuntimeWorkerActiveGeneration`. В рамках одного вызова удалить запись подготовки и вернуть квитанцию. При доказанном отказе до смены снять только добавленную ссылку. Исключение после возможной смены даёт неизвестный исход.
- [ ] 6. В `build_discard` убирать только подготовленный объект данной попытки. В `build_release` сопоставить сохранённый корень, ключ и манифест, запретить удаление активного корня. Возвратить квитанцию с идентификатором операции. Не отключать регистрацию. Исключить служебные элементы из пользовательского пространства имён.
- [ ] 7. Проверить сгенерированные инструкции через `parse_raw_module(source, PythonParserTarget.from_generated())`. Управляемая цель проверяет последовательность, выдаёт настоящие внешние форматы и хранит объекты, их состояние и связи. Возвращать наблюдаемые факты только после проверки в `receipts.py`. Отдельно подменить и потерять ответ после каждого эффекта.
- [ ] 8. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 9. Зафиксировать изменения этой задачи коммитом `feat(worker): retain exact worker roots across confirmed switches`.

### Задача 11. Точки и карты опубликованных версий · W2, W7–W9, W13

**Файлы** `src/onec_runtime/worker_breakpoints.py`, `src/onec_runtime/execution/worker_breakpoint_workspace.py`, `src/onec_runtime/execution/worker_points.py`, `tests/unit/worker_target.py`.

**Тесты** `tests/unit/test_worker_points_port.py`, `tests/unit/test_worker_points_projection.py`, `tests/unit/test_worker_reconciliation.py`.

**Интерфейсы** `WorkerPoints` в `execution/worker_points.py` реализует `PointsPort` с существующим `BreakpointWorkspaceController`. `prepare(views, policy) -> PointPlan` удерживает версию и прежние установки. `install(plan)`, `commit(plan)`, `restore(plan)` используют один план. Вход содержит актуальную и удержанные проекции, ревизии и физические локаторы.

- [ ] 1. `test_reload_conflicts` для включённой и выключенной несовместимой точки проверяет `STRICT`, `RESET_INCOMPATIBLE`, отчёт после успеха и откат при отказе. `test_shared_slot` проверяет две карты к одному локатору. `test_workspace_commit_lost_after_swap` ожидает `assert status.confirmed_root == g3.key` при закрытой выдаче. Проверить исходные служебные, обычные и CAPTURE-установки.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_points_port.py tests/unit/test_worker_points_projection.py tests/unit/test_worker_reconciliation.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. Вынести алгоритмы `resolve_source_line` и подготовки определений из `worker_breakpoints.py` в `execution/worker_points.py`. Оставить адаптеру старого владельца передачу текущих определений вместо копии реестра. Для нового порта использовать `bsl.source`, размещения и каскады, без `bsl.source_maps` и прежнего `WorkerGenerationDebugView`. До переключения потребителей новый модуль импортирует только порт, результаты BSL и `breakpoint_workspace.py`, включая типы его публичных входов. Переиспользовать существующего владельца определений, старый путь чтения стека не переносить в Worker. Физическая строка при неточной исходной позиции сохраняет фактическую точность.
- [ ] 4. По алгоритму `execution/worker_breakpoint_workspace.py` применять к одному контроллеру объединение физических мест всех требуемых версий. Не дублировать установку для общего локатора. Сохранить служебные, пользовательские, CAPTURE-места и текущий режим защиты. Версию перепроверять до эффекта. При её смене до операции отклонять устаревший план.
- [ ] 5. При `STRICT` включённая несовместимая точка препятствует переключению, выключенная сохраняется. При явно выбранном `RESET_INCOMPATIBLE` удалить доказанно несовместимое определение во всех версиях, включая выключенное. До подтверждения переключения подготовить отчёт, после — опубликовать. Неизвестное состояние установки требует сверки, несовместимость из него не выводится.
- [ ] 6. При отказе до смены восстановить предыдущий набор. После подтверждённого переключения повторять разрешено только требуемое локальное согласование. В тестах проверить число фактических вызовов `set_breakpoints` и отсутствие второго `swap_root`.
- [ ] 7. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 8. Зафиксировать изменения этой задачи коммитом `feat(worker): reconcile breakpoint plans across retained generations`.

### Задача 12. Снятие удержаний и незавершённая очистка · W8, W9, W11

**Файлы** `src/onec_runtime/application/worker/release.py`, `src/onec_runtime/domain/worker/catalog.py`, `src/onec_runtime/infrastructure/worker/registrations.py`, `tests/unit/worker_target.py`.

**Тесты** `tests/unit/test_worker_release.py`, `tests/unit/test_worker_roots.py`, `tests/unit/test_worker_registration_adapter.py`.

**Интерфейсы** `release(pin: Pin, *, catalog, points, target) -> ReleaseResult`, `release_handle(handle, *, catalog, points, target) -> ReleaseResult`. Результат различает завершённое снятие, доказанный отказ с обязательством и неопределённый исход с сохранённым вызовом. Точная операция привязана к сеансу, цели, версии плана и корню.

- [ ] 1. `test_last_pin_removes_exact_old_root` удерживает два снимка G2, освобождает G3 и оба G2 по одному. Проверить карту оставшихся корней и число удалений. `test_release_does_not_disconnect` публикует А → Б → А с нулём промежуточных удержаний и проверяет `assert sent_artifacts == [a, b]`. `test_late_release_receipt` меняет цель до получения ответа.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_release.py tests/unit/test_worker_roots.py tests/unit/test_worker_registration_adapter.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `catalog.py` перед освобождением установить принадлежность точной ссылки и определить исчезающие размещения. Для активного поколения или остающихся удержаний физический корень сохранить. Публичная ссылка после вытеснения не освобождает независимый pin. Проверить повторное, чужое и устаревшее освобождение.
- [ ] 4. В `release.py` согласовать места по оставшимся версиям. Адресно удалить прежний корень только при последней ссылке. Зафиксировать снятие в каталоге по подтверждению. Для многошаговой операции хранить достигнутый шаг. Завершённую часть не посылать повторно. При неизвестном исходе заблокировать зависимую очистку до сверки или подтверждённого окончания данной цели.
- [ ] 5. В `registrations.py` сохранить пригодную регистрацию при нуле ссылок на корень. Очищать реестр цели после подтверждённого завершения этой инкарнации. Ошибка очистки не меняет подтверждённый результат публикации. Проверить, что освобождение одной версии не удаляет используемые другими данные или свидетельства открытой попытки.
- [ ] 6. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 7. Зафиксировать изменения этой задачи коммитом `feat(worker): release retained roots independently of physical registrations`.

### Задача 13. Два входа в одном сеансе · W7, W10, W16–W18, W20–W22

**Файлы** `src/onec_runtime/application/worker/service.py`, `src/onec_runtime/worker_models.py`, `src/onec_runtime/execution/composition.py`, `src/onec_runtime/execution/contracts.py`, `src/onec_runtime/execution/worker_ticket.py`, `src/onec_runtime/session.py`, `src/onec_runtime/execution/public_facade.py`, `docs/python-api.md`, `src/onec_runtime/execution/worker_services.py`, `src/onec_runtime/execution/post_bootstrap.py`, `src/onec_runtime/execution/worker_activation.py`, `src/onec_runtime/execution/worker_module_lifecycle.py`, `src/onec_runtime/execution/AGENTS.md`, `tests/unit/worker_cases.py`.

**Тесты** `tests/unit/test_worker_service.py`, `tests/unit/test_worker_session_composition.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** `build_worker_services(session_id, metadata, revisions, registrations, packer, header) -> WorkerService` в `execution/worker_services.py`. На один сеанс один экземпляр. `WorkerService.publish_methods(declarations: tuple[MethodDecl, ...], *, target, points) -> PublicationResult` и `load_modules(sources: tuple[ModuleInput, ...], *, target, points, policy) -> PublicationResult`. Для файлового входа `load_path(path, *, target, points, policy)` делегирует загрузке модулей. В `RuntimeSession.load_worker_modules` принять `tuple[WorkerModuleUnit | TemporaryModule, ...]`. Сохранить результат `WorkerGenerationHandle` для обоих видов входа.

- [ ] 1. `test_methods_need_only_declarations` передаёт результат настоящего компилятора без объекта ячейки. `test_two_inputs_share_catalog` чередует публикацию методов и модулей по G1–G4. Проверить `assert service.snapshot().generation.number == 4`, отсутствие второго хранилища, общий порт в пределах операции и отсутствие прямого обращения к RDBG. `test_first_module_without_notebook` проверяет поколение только из общих модулей. В `test_session_temporary_without_project` загрузить пакет временных модулей без настроенного каталога. В `test_project_input_requires_metadata` проверить отказ для обычной ревизии и файлового входа без проекта. На реальном `RdbgArbiter` проверить потерю ответа партии и неверную квитанцию переключения после получения ответа. Обе ситуации удерживают билет. Сверка не отправляет повторную команду и не пропускает вмешивающуюся мутацию.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_service.py tests/unit/test_worker_session_composition.py tests/unit/test_worker_dependencies.py -q`. Новый пример должен упасть на отсутствующем контракте или неверном результате.
- [ ] 3. В `service.py` связать задачи 4–12. При пустой дельте вызвать только `rebind` и вернуть `unchanged`. Преобразовать `PreparationError` в `rejected` без попытки. При публикации методов сохранять действующую политику `STRICT`. При изменении состава сформировать полную композицию, артефакты и передать их в единый протокол задачи 8. Вернуть снимок подтверждённой версии. Для диагностики отказа использовать исходники отправленного кандидата. Предоставить `snapshot`, `retain`, `release`, `release_handle`, `status`, `reconcile` через того же владельца.
- [ ] 4. В `execution/worker_services.py` собрать зависимости без импорта `session`, `post_bootstrap` или старого конвейера ячеек. Ввести `bind_publication(service, port, runner, target_id, workspace) -> tuple[PublicationPort, PointsPort]`. Для одной принятой операции связать вызов адаптера с `runner(port, instruction)` на выданном порту, а установки с тем же портом. Маршрут выбирает прежний контроллер. Объект незавершённого вызова остаётся у владельца порта. Запретить повторный `submit`, `Continue` и новое чтение событий. В `execution/worker_ticket.py` перевести `unknown` и `points_pending` в `OutcomeUnknown`, включая неопределённость без ожидающего вызова. Продолжать попытку через `RdbgArbiter.reconcile` на том же билете с новым портом. Хранить состояние попытки отдельно от порта с ограниченным сроком жизни. Те же правила применить при восстановлении и освобождении. Изолировать `SubmissionReceipt` от загрузки устаревших типов ячеек в `contracts.py`.
- [ ] 5. В `execution/post_bootstrap.py` заменить создание параллельных реестров вызовом фабрики одного сервиса. В `worker_activation.py` и `worker_module_lifecycle.py` убрать собственные изменяемые `_published`, `_base_artifacts`, `_confirmed`, `_api_owned_handle`. Оставить преобразование входов и выдачу установленных форматов по данным сервиса. Сохранить форму и ссылочную идентичность публичного handle на внешней границе. Каталогу передавать непрозрачную ссылку без импорта старого `worker_universe`. Обновить описание владельцев и правила роста каталога в `execution/AGENTS.md` вместе с переносом.
- [ ] 6. В `session.py` и `public_facade.py` передать пакет одному владельцу подготовки из задачи 6. Вынести `WorkerModuleUnit(source: OriginalSource)` и `WorkerGenerationHandle` с прежними полями и сравнением по идентичности в `worker_models.py`. Подключить их к сеансу и сборке в `execution/composition.py`. Проверить преобразование реальных входов в сервис, сохранить явный тип `TemporaryModule`. Снять безусловное требование каталога для пакетной загрузки, оставить строгую проверку пути у файлового входа. Убрать дублирование проверок имён. Обновлять индекс исходников только после подтверждения, не присваивать временным ревизиям файловые пути. В `docs/python-api.md` показать оба входа и смешанный пакет после подключения к сеансу.
- [ ] 7. В `test_worker_session_composition` импортировать и выполнить реальную фабрику с управляемым портом и настоящим контроллером рабочего пространства. Убедиться, что два сеанса не видят состояния друг друга. Проверку подключения через полный bootstrap вести отдельно. Не заменять неимпортируемые модули подделками через `sys.modules` и не возвращать удалённый слой исполнения.
- [ ] 8. Повторить команду шага 2. Все новые сценарии должны пройти.
- [ ] 9. Зафиксировать изменения этой задачи коммитом `refactor(worker): compose a single worker service at the session boundary`.

### Задача 14. Сквозная проверка пяти пакетов · W1–W22

**Файлы** `tests/unit/worker_target.py`, `tests/unit/worker_cases.py`, `tests/integration/test_worker_generation_1c.py`.

**Тесты** `tests/unit/test_worker_generation_flow.py`, `tests/unit/test_worker_generation_cost.py`, `tests/unit/test_worker_dependencies.py`.

**Интерфейсы** Входы — `build_worker_services` и `bind_publication` из задачи 13. Результат — измеренные вызовы компилятора, компоновщика, упаковщика и цели плюс фактические снимки, квитанции, диагностические проекции и удержания. Производственные интерфейсы не расширять счётчиками.

- [ ] 1. Собрать `test_generation_walk` для G1 → G2 → G3 → G4, `test_map_only_then_module_then_method` для A@1 → A@2, `test_replacement_with_catalog_growth` для Б@2. Сначала проверить чувствительность наблюдателя на отдельном прогоне с действительно изменённым А. Он обязан увидеть анализ, упаковку и регистрацию А. Для проверки потери ответа прерывать транспорт после записи фактического эффекта. В `test_mixed_module_publication` загрузить проектный и временный модули в обеих очередностях. Для W21 отдельно начать новый сеанс без проекта, проверить замену, удержание и отсутствие переноса имён в следующий сеанс.
- [ ] 2. Запустить `uv run python -m pytest tests/unit/test_worker_generation_flow.py tests/unit/test_worker_generation_cost.py tests/unit/test_worker_dependencies.py -q`. Временно внести в тестовый сценарий повторную упаковку А. Проверить, что ожидание нулевой стоимости падает именно на этом счётчике, затем убрать искусственный вызов.
- [ ] 3. В `worker_target.py` считать реальные вызовы по каноническому имени, верхнеуровневым отправкам, элементам каждой партии и фактическим переключениям. В `test_worker_generation_cost.py` проверить строго нулевые счётчики для неизменённых модулей и одну сборку модуля ноутбука при совместной замене F и добавлении H. Не делать вывод о числе сборок только по совпадению последнего результата.
- [ ] 4. В `test_worker_generation_flow.py` проверить цепочку ниже, включая обратную проекцию конкретного символа. На отказе сверить прежнее поколение, на неизвестном результате проверить запрет зависимой операции и отсутствие повторной отправки. Подтвердить, что стандартные представления результатов и ошибок не содержат пользовательского исходника и приватных локаторов. Для W22 отклонить смешанный пакет с конфликтом имени и убедиться, что ни один новый модуль из него не виден.
- [ ] 5. В отдельно собираемом `tests/integration/test_worker_generation_1c.py` подготовить опциональный `test_retained_worker_roots_without_running_frame_live` в существующем контуре. Наблюдать объект G2 после смены корня, состояние до и после точного освобождения, сохранение регистрации при А → Б → А. В `test_internal_function_and_common_module_name_live` проверить сгенерированный BSL по §3.4. Пусть `М.F()` возвращает маркер перегрузки, а `М().F()` — другой маркер от объекта, который вернула функция. Сверить оба результата в одном методе. В `test_new_project_and_temporary_modules_live` проверить проектный модуль до обновления базы, временный без файлов и конфликт временного имени с модулем на цели до инициализации. Запускать только по условиям ниже.
- [ ] 6. Повторить команду шага 2. Все новые сценарии должны пройти. Выполнить итоговые проверки ниже и записать фактические ограничения до закрытия этапа.
- [ ] 7. Зафиксировать изменения этой задачи коммитом `test(worker): cover end-to-end generation reuse and retention`.

## Контрольный проход и доказательства

Для W16 взять две реальные ревизии и сравнить именно выход компилятора. Первый фрагмент дополняет `test_map_only_then_module_then_method` из задачи 14.

```python
method = "Функция F()\n    Возврат 42;\nКонецФункции\n"
g = "Функция G()\n    Возврат 1;\nКонецФункции\n"
a1 = cell("Сумма = 1;\n" + method + g, "A", 1)
a2 = cell("Сумма = 2;\nСумма = Сумма + 1;\n" + method + g, "A", 2)
assert a1[0].executable.text == a2[0].executable.text
assert a1[0].source.ref != a2[0].source.ref
delta = merge_methods(a1, a2)
assert delta.added == delta.replaced == ()
assert delta.bindings[0].source is a2[0].source
```

В сквозном тесте передавать `a1` и `a2` через `publish_methods`. Измерять строку слова `Возврат` в F через карты удержанных снимков. Проверять счётчики на границах компонентов, включая все партии и повторные обращения к кешу.

| Переход | Наблюдаемое состояние | Что измерить |
|---|---|---|
| Первая ячейка с F и G | G1, привязки A@1 | Один EPF ноутбука, подтверждение смены корня |
| A@2 добавляет строку перед F | Тот же G1. Позиция метода через первый pin ведёт на строку 3, через второй на строку 4 | 0 компоновок, упаковок и удалённых мутаций |
| Загружены `Расчёты`, используют `Скидки` | G2 с прежней привязкой A@2, в поле оригинал | Зависимость определена при первой компиляции. До смены удержать G2 |
| Загружена перегрузка `Скидки` | G3, новый экземпляр `Расчётов` получает перегрузку | Для `Расчётов` 0 разборов, анализов, генераций BSL, упаковок и отправок. Удержать G3 |
| B@2 заменяет F и добавляет H | G4, G сдвигается. Карта G к A@2 сохранена | Одна сборка EPF ноутбука. В G2 и G3 сохранены объекты и связи |
| Повтор старой A@1 | Возвращается прежняя реализация F, H остаётся | При отказе переключения G4 и его карты сохраняются |
| Отдельный сценарий А → Б@1 → В | Б@2 впервые обращается также к Г. Каталог вырос | Для А и В все пять счётчиков равны нулю. Результат Б@2 содержит связь с Г |
| Проектный `Расчёты` и временный `ПробныеСкидки` образуют цикл | Обе очередности дают одни и те же связи. Загружена новая ревизия только `ПробныеСкидки` | Для `Расчёты` все пять счётчиков равны нулю. Новый корень использует новую версию `ПробныеСкидки`, удержанный сохраняет прежнюю |
| Удержания освобождены в другом порядке | Удалены только больше не используемые неактивные корни | Квитанции точной цели, корректный набор точек. Возврат тех же байтов не создаёт новую регистрацию |

### Что считается завершением

1. Выполнить все команды задач, затем `uv run python -m pytest tests/unit -q`. Сравнить ошибки сбора с исходным состоянием по именам модулей и причинам. Новые или затронутые поломки устранить в соответствующей задаче. Непройденный общий прогон остаётся непройденным при любом числе успешных отдельных проверок.
2. Проверить `uv run python -m pytest tests/unit/test_worker_activation_composition.py tests/unit/test_worker_module_lifecycle_service.py tests/unit/test_worker_mutation_runner.py tests/unit/test_runtime_rdbg_single_owner.py -q` через действующих владельцев. Мигрировать касающиеся Worker фикстуры на реальные результаты новых производителей. Если сборку блокирует прежний путь исполнения, указать точный импорт и границу непроверенного пути. Отдельный прогон фабрики не доказывает работоспособность `RuntimeSession`.
3. Выполнить `git diff --check` и проверить зависимости по итоговому дереву, включая динамические и локальные импорты. Убедиться, что одновременно не создаются старый и новый владельцы. При переходе на оставшихся потребителей удалять устаревшую реализацию только после проверки всех ссылок.
4. **Отдельная квалификация 1С** возможна при явном разрешении, установленной совместимой платформе, временной базе и выполненных предусловиях существующего контура. Для `ONEC_RUN_WORKER_UNIVERSE_INTEGRATION=1` использовать `uv run python -m pytest tests/integration/test_worker_generation_1c.py -q -rs`. Если доступны прежние зависимости, дополнительно проверить `uv run python -m pytest tests/integration/test_worker_universe_1c.py -k original_overloaded_cycle_and_registration_coexistence_live -q -rs`. Хранить материалы запуска за пределами репозитория. Явно различать успех, пропуск и несовместимость условий. Полная проверка ноутбука и исполнительных маршрутов здесь не заявляется.

Готовность отмечать отдельно для статических пакетов, пути публикации с управляемой целью, интеграции в сеанс и квалификации на 1С. Изменения по этому плану не включают запуск пользовательских инструкций ячейки.
