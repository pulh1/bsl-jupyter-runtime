# Статическая компиляция BSL-ячейки — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Реализовать независимый от живого сеанса статический компилятор BSL-ячейки, возвращающий неизменяемый `CompiledCell` или адресную `CompilationDiagnostic`.

**Architecture:** Один проход лексера и сгенерированного парсера по видимому исходнику; сохраняем его дерево, строим существующие mapped-проекции объявлений и тела и выполняем только статический анализ. Новый вход добавляется рядом с действующим pipeline v0.1.23, не переключая его. Выбор маршрута, связывание с живым namespace и Worker, изменение цели, кеш фасада и исполнение остаются последующим этапам.

**Tech Stack:** Python проекта, существующий BSL lexer и generated semantic parser, frozen dataclasses, существующие `MappedSource`/`SourceMap`, pytest.

**Spec:** [Контракт статической компиляции](../../architecture/2026-12-05-runtime-static-compilation-contracts.md); [DDD-проект](../../architecture/2026-12-03-runtime-ddd-proposal.md); [Сверка инвариантов](../../architecture/2026-12-05-runtime-target-invariants-mapping.md).

**Статус:** Проект плана для согласования и независимого ревью. Базовый срез — `e62a1f2` / `v0.1.23`. Реализация, подключение нового компилятора к runtime и live-приёмка не выполняются при составлении плана. Дополнение автора плана к спецификации: сохранить единственную неизменяемую последовательность исходных токенов в `CompiledCell`; для V1 вернуть одну основную диагностику, сохранив дополнительные диапазоны (например при дубликате). Эти два технических решения вынесены на ревью вместе с планом.

## Global Constraints

- Граница: `BslCompiler.compile(source: str, source_ref: SourceRef) -> CompiledCell | CompilationDiagnostic`. Никаких `SessionSnapshot`, MAIN/CAPTURE-параметров, `CompilerProfile`, `compiler_id`, `RuntimeSession`, RDBG, живого каталога Worker и фактического writeback.
- Один поддерживаемый язык BSL-ячеек. Один успешный компилят можно читать неоднократно в пределах процесса; никакого контракта сериализации между версиями. Кеш не входит в обязанности компилятора; его будущий ключ — полный `SourceRef` после сверки хеша текста.
- D14: явный доступ к кадру только через специальную форму `КонтекстОтладки.Имя`; распознаваемый альтернативный доступ недопустим. D15: оба имени `Результат`/`РезультатИнструкции` обычны. D9: не удалять аргументы и не проверять арность синтаксически корректного вызова до исполнения. C04: статические корни — кандидаты, не свидетельства выполненной записи.
- На верхнем уровне `Для`/`Для Каждого` объявляют обычные notebook-имена, а внутри метода остаются в области метода. Свободное обращение к встроенному отладочному контексту внутри объявленного метода запрещено; явно переданный параметр с таким именем допустим.
- Методы могут перемежаться с операторами; все объявления видимы лексически во всей ячейке, порядок операторов тела сохранён. Статическая ошибка любой части не даёт частичного компилята.
- `source` — точный переданный текст, без нормализации пробелов, комментариев, CRLF и Unicode. `SourceRef = SourceUnitRef`. Ошибка входного контракта и внутренний сбой — исключения, а не ошибочно приписанная пользователю BSL-диагностика.
- Сохраняем действие всех действующих правил репозитория, в частности `AGENTS.md`, `src/onec_runtime/AGENTS.md`, `tests/AGENTS.md`. Действующий исполнительный путь и существующие тесты его прежней семантики остаются неизменными. Новая семантика появляется в новом компиляте; её физический эффект относится к будущему связывателю.
- `generated_semantic_parser.py` не редактируется вручную. В этом срезе исправляем потерю пропущенного аргумента на адаптере готового AST, не меняя грамматику, генератор и поведение старого lowering. Если независимое ревью предпочтёт исправление grammar, это отдельная дельта с регенерацией по закреплённому parsergen и проверкой старых потребителей, а не скрытая правка в этом плане.
- Не коммитить ИБ, credentials, raw live evidence, локальные пути; все тестовые исходники синтетические. Live 1С и notebook acceptance не входят в этот этап. Запускать focused tests первыми, затем offline gate `uv run python -m pytest tests/unit -q`; не считать skipped/incompatible или offline PASS подтверждением live.

## 1. Границы файлов и контракты

### Что создаём, что меняем, что оставляем

| Файл | Действие и ответственность |
|---|---|
| `src/onec_runtime/bsl/compilation/cell/compiled_cell.py` | Новые immutable data contracts, `NameUse`, `SyntaxPart`, `MethodDecl`, `CompiledCell`, `CompilationDiagnostic`; алиас `SourceRef`; узлы готовой грамматики, а не вторая AST-модель. |
| `src/onec_runtime/bsl/compilation/cell/syntax.py` | Один лексический и синтаксический проход, нормализация потерянного ведущего пропуска аргумента; чистый выделитель и построитель проекций без `WorkerExport`/каталога. |
| `src/onec_runtime/bsl/notebook_cells.py` | Выделить существующие общие алгоритмы проекций в `cell_syntax.py`; сохранить старый `split_notebook_cell` и все его возвращаемые `NotebookCellProjection`, `WorkerExport`, combined worker projection и поведение ошибки дублей. |
| `src/onec_runtime/bsl/static_analysis.py` | Лексические области, точные `NameUse`, методы/дубли, static frame references, правила D14/D15, счётчики. Никаких текстовых правок на исполняемый код. |
| `src/onec_runtime/bsl/static_validation.py` | Снимок-независимые ограничения уже поддерживаемого языка в тех же лексических областях. Не переносить сюда вычисление с живыми aliases, `_initial_context`, `_exports` и route policy. |
| `src/onec_runtime/bsl/compilation/cell/compiler.py` | Публичный `BslCompiler()`; соединение шагов, диагностика, один результат. |
| `src/onec_runtime/bsl/semantic_lowering.py` | Не использовать как новый компилятор. Оставить старый маршрутный lowerer и его публичный контракт; переиспользовать локальные алгоритмы анализа через точечное выделение чистых функций только там, где они действительно общие. Если выделяются helper-ы, старые вызовы сохраняют прежние параметры/результаты и проходят существующие тесты. |
| `tests/unit/test_bsl_compiled_syntax.py`, `test_bsl_static_analysis.py`, `test_bsl_compiler.py` | Контрактные проверки новых швов и публичного входа, не имитация удалённого выполнения. |

Не менять `execution/common.py`, `execution/contracts.py`, `execution/pipeline.py`, `main/capture` policy, Jupyter/MCP/VS Code, BSL расширение. Не подключать новый компилятор к старому runtime. Старый `CommonCell` и новый `CompiledCell` могут сосуществовать до отдельного этапа миграции. Публичные импорты нового входа из `onec_runtime.bsl.compiler`; глобальный экспорт из `bsl/__init__.py` не обязателен.

### Переиспользуемые интерфейсы (контракты остаются прежними)

| Сущность | Используемый интерфейс и гарантии | Изменение |
|---|---|---|
| [`Token`, `tokenize`](../../../src/onec_runtime/bsl/language/lexer.py#L59) | `tokenize(source: str) -> list[Token]`; `Token(type, text, start, end)` frozen, координаты исходника. Результат один раз превращается в tuple. `BslLexError.span/code` доступны без извлечения текста исключения. | Нет. |
| [`PythonParserTarget`](../../../src/onec_runtime/bsl/language/parser_target.py#L27) | `from_generated()`, `new_instance()`, `parse_tokens_ast(tokens: Sequence[Token], entrypoint: str) -> Any`. Передаём `ЯчейкаНоутбука`; курсор изолирован на один вызов. `BslParseError.span/code` — исходные ошибки. | Не изменять manifest или build-time API. Не использовать `parse_ast(source, ...)` после отдельной токенизации. |
| [Generated AST](../../../src/onec_runtime/bsl/language/generated_semantic_parser.py) | Frozen/slotted dataclasses, именованные поля, `SourceSpan`, вложенные tuple. `NotebookCell.Elements`, `Method.Declaration`, `AccessChain.Root/Arguments/Postfix`, `CallArguments.Items`, `ArgumentList.Items`, `CodeBlock.First/Rest`. В публичном `SyntaxPart.nodes` удерживаем эти узлы, не курсор. | В новом адаптере только нормализация пропущенного ведущего слота; не ручное редактирование generated classes. |
| [`SourceUnitRef`, `SourceSpan`, `source_sha256`](../../../src/onec_runtime/bsl/source_maps.py#L50) | `SourceUnitRef(kind, unit_id, revision, source_sha256)`; span `[start,end)` в code points, ревизия >=0; `source_sha256(text)` exact UTF-8. | Не создавать дубликат `SourceRef` или альтернативную схему координат. |
| [`mapped_visible_source`, `MappedSource`, `SourceMap`](../../../src/onec_runtime/bsl/source_maps.py#L1745) | `mapped_visible_source(text, unit) -> MappedSource` сверяет digest и даёт тождественную карту. `MappedSource.text`, `.source_map` read-only; `map_offset(offset) -> MappedOffset` с `relation`, `unit`, `origin_span`, `synthetic_region`, anchor. | Нет. Карты внутри одного компилята ведут к одному SourceRef; общий `SourceMap` сохраняет multi-origin capability для следующих этапов. |
| [`SourceTransformBuilder`](../../../src/onec_runtime/bsl/notebook_cells.py#L190) | `copy(SourceSpan)`, `synthetic(text, anchor_span, region)`, `build(SourceArtifactKind) -> MappedSource`; существующий механизм покрытия, стыков, EOF и композиции. | Переиспользовать геометрию выделения и вставки `Экспорт`/`\n`. Нет преобразования тела ради исполнения. |
| [`NOTEBOOK_PLATFORM_GLOBALS`, `WORKER_PLATFORM_GLOBALS`](../../../src/onec_runtime/bsl/platform_globals.py) | `frozenset[str]` известных кандидатов платформы; не окончательная привязка. | Нет. `Сообщить`/`Message` при незатенённом вызове можно пометить `platform_candidate`; это не перехват вызова. |
| [`SemanticNotebookLowerer` scope helpers](../../../src/onec_runtime/bsl/semantic_lowering.py#L404) | Переиспользовать обход dataclass-полей, bare assignment, method implicit locals, shape checks, регистронезависимое сопоставление. Старые `_method_implicit_locals`, `_is_direct_name`, `_has_call` служат исходными алгоритмами. | Извлекать чистую логику, не вызывать mutable `SemanticNotebookLowerer` с пустым фиктивным snapshot. Top-level loop scope, result names, frame scope намеренно меняются для нового компилята. |

### Точные новые типы и публичная гарантия

```python
from dataclasses import dataclass, field
from typing import Literal, Protocol
from onec_runtime.bsl.lexer import Token
from onec_runtime.bsl.source_maps import MappedSource, SourceSpan, SourceUnitRef

SourceRef = SourceUnitRef

class SyntaxNode(Protocol):
    @property
    def span(self) -> SourceSpan: ...

@dataclass(frozen=True, slots=True, repr=False)
class NameUse:
    name: str
    span: SourceSpan
    binding: Literal['parameter', 'local', 'cell_method', 'notebook_name',
                     'platform_candidate', 'unbound', 'debug_field']
    use: Literal['read', 'call', 'assign', 'through']

@dataclass(frozen=True, slots=True, repr=False)
class SyntaxPart:
    nodes: tuple[SyntaxNode, ...]
    source: MappedSource = field(repr=False)
    references: tuple[NameUse, ...] = field(repr=False)

@dataclass(frozen=True, slots=True, repr=False)
class MethodDecl:
    name: str
    name_span: SourceSpan
    syntax: SyntaxPart = field(repr=False)

@dataclass(frozen=True, slots=True, repr=False)
class CompiledCell:
    source_ref: SourceRef
    visible: MappedSource = field(repr=False)
    declarations: tuple[MethodDecl, ...] = field(repr=False)
    body: SyntaxPart | None = field(repr=False)
    tokens: tuple[Token, ...] = field(repr=False)

    @property
    def requires_debug_context(self) -> bool: ...
    @property
    def potential_direct_write_roots(self) -> tuple[str, ...]: ...

@dataclass(frozen=True, slots=True)
class CompilationDiagnostic:
    stage: Literal['lex', 'parse', 'static']
    code: str
    source_ref: SourceRef
    span: SourceSpan
    message: str
    related_spans: tuple[SourceSpan, ...] = ()

class BslCompiler:
    def __init__(self) -> None: ...
    def compile(self, source: str, source_ref: SourceRef) -> CompiledCell | CompilationDiagnostic: ...
```

`SyntaxNode` — структурное обозначение возвращённого immutable узла generated parser, а не адаптер каждого AST-узла. Конкретные именованные поля и упорядоченные дочерние узлы остаются доступными. Один полный набор исходных `tokens` хранится на компиляте (не копировать на каждый `SyntaxPart`): это обеспечивает точные координаты имён и последующую обработку без повторного разбора исходника. Служебные вставки видны через mapped-проекции, не притворяются исходными токенами. `MethodDecl.syntax.nodes` содержит полный `Method`, параметры, декорации, объявление, тело; `body.nodes` — верхнеуровневые операторы в исходном порядке. `NameUse.span` — диапазон написания имени в видимом исходнике; `debug_field` записывает первое имя поля и его span, а AST сохраняет цепочку целиком. Классификация не означает existence/value в 1С. `requires_debug_context` вычисляется из `body.references` с `debug_field`; `potential_direct_write_roots` — только записи `debug_field/assign`, регистронезависимо без дубликатов в порядке первого исходного вхождения с его написанием. Для `body=None` — `False` и `()`.

Внутреннее состояние parser cursor и список токенов не покидают вызов. Узлы сохраняют только immutable поля; проверять на самом графе результата, а не только наличие `frozen=True` верхнего класса. `visible` сохраняет даже пустой или комментарный исходник. Компилят гарантированно связан с `source_ref` и картами ровно своего текста. Если пользователь вручную конструирует подложную dataclass, это не доверенная capability исполнения; никаких новых прав CompiledCell не выдаёт.

### Диагностика и входы

Одна основная `CompilationDiagnostic` без частичного результата. Принципиальные коды: переносим `BslLexError.code`/`BslParseError.code`, `duplicate_method`, `bare_capture_namespace`, `capture_root_shape`, `capture_namespace_alias`, `reserved_runtime_namespace`, `bare_access_chain_statement`, `raise_continuation`, `context_protocol_dynamic_execution`, `reserved_worker_protocol_local`, `reserved_worker_protocol_member`, `context_alias_escape`; новый код для свободной frame-ссылки внутри метода — `debug_context_in_method` (имя кода можно уточнить на ревью до реализации). `message` — фиксированное безопасное описание по коду, без `str(error)`, токена с пользовательским текстом, repr AST, пути и traceback. Детерминированный порядок диагностики: проверка входа (исключение API), lexer, parser, дубликаты объявлений, статические правила тела, лексический анализ методов в исходном порядке, затем анализ тела. Внутри каждой фазы обход в исходном порядке; не обещаем найти самую раннюю из всех ошибок разных фаз. Дубликат указывает на второе объявление, `related_spans` на первое. Нулевой диапазон допустим для недостающего токена; не переписывать смещение действующего parser error на произвольный EOF.

`compile` проверяет `source` и `SourceUnitRef`, включая exact hash, **до** токенизации. Несогласованный хеш, неверный тип аргумента либо сломанный внутренний AST/mapper — `ValueError`/`TypeError`/внутренняя ошибка, а не BSL-диагностика. История пары «книга/ячейка + revision» и адаптер, который назначает opaque `unit_id`, остаются за границей. Имя источника не строится из сырого URI. Ошибка арности синтаксически корректного вызова, неизвестное нативное имя, отсутствие кадра, деление на ноль не являются статической ошибкой.

## 2. Инварианты и тестовая стратегия

Тесты ниже проверяют наблюдаемые отличия или защищают конкретные границы. Не дублировать все тесты lexer, grammar, состава `SourceMap` и legacy lowerer: их уже существующая регрессионная сеть проверяется общим focused gate. Новый компилятор проверяем настоящим поставляемым парсером; подменяем только счётчик вызовов/проверку сбоя, а не семантический результат. Не сравнивать огромные repr AST и не требовать конкретного количества промежуточных объектов; нужны вхождения, связи и координаты, которые сможет использовать следующий потребитель.

| ID | Инвариант/сбой, который ловим | Владелец проверки |
|---|---|---|
| SC01 | Вход — один точный исходник; одна токенизация и один разбор `ЯчейкаНоутбука`; повторное чтение компилята не парсит снова. Потерянная ведущая пустая позиция аргумента не пропускается. | T1, T5 |
| SC02 | Полные методы и тело разнесены, порядок операторов сохранён, пустая и method-only формы различимы; статический сбой всей ячейки не возвращает методы. | T2, T5 |
| SC03 | Повторяющийся текст адресует своё вхождение, стык и добавленный `Экспорт` синтетические, EOF каждой части — собственная граница; один SourceRef, без чужой ревизии. | T2, T5 |
| SC04 | Лексическое разрешение отделено от runtime binding: счётчики верхнего уровня notebook, внутри метода local; forward call и одинаковое имя value/call; неизвестное нативное имя допустимо. | T3 |
| SC05 | D14 и free Worker frame: статический доступ форма/область, явный аргумент допустим, валидная ссылка на кадр не зависит от наличия сеанса. | T3, T4 |
| SC06 | C04: чтение/вложенная мутация не является переприсваиванием корня, статическое условие не притворяется фактами исполнения; порядок и дедупликация кандидатов. | T3 |
| SC07 | D9/D15: оба result names обычны; все слоты аргументов и вложенные вызовы остаются; синтаксически корректная избыточная арность не отклоняется. | T1, T3, T5 |
| SC08 | Доказуемые по тексту запреты прежнего notebook-контракта, включая служебный контекст, не исчезают; alias из прошлой ячейки не выдумывается. | T4 |
| SC09 | Входные ошибки отделены от BSL-диагностики; ошибка содержит точный source/span, нет raw текста и частичного компилята. | T3, T4, T5 |
| SC10 | Глубокая неизменяемость и независимость параллельных разборов; одинаковый текст разных source/revision не смешивает provenance. | T5 |

## Review Focus

- `F(,A)` и `F(,)`: потеря первого пропуска незаметно меняет семантику даже без lowering — T1.
- `Счетчик=7; Для Счетчик=...` и одноимённый счётчик метода: случай, где старая цель `local` нарушает текущий контракт — T3.
- Два одинаковых оператора вокруг объявления, EOF проекции, CRLF и non-BMP — T2.
- `Сообщить(F(), G())` с вложенным обращением к кадру: нельзя увидеть только первый аргумент или скрыть `requires_debug_context`; `Сообщить(1,2,3)` не сокращать — T3/T5.
- Один компилят после второго/параллельного разбора и `A → B → A`: нельзя выдать чужие координаты, сырой текст в диагностике или мутировать первый результат — T5.

## 3. План реализации (не исполнять до утверждения)

Общий helper для новых `tests/unit` (добавить в соответствующий тестовый файл или общий локальный fixture, когда он действительно нужен):

```python
from onec_runtime.bsl.source_maps import SourceUnitKind, SourceUnitRef, source_sha256

def ref(text: str, unit_id: str = 'synthetic-book:cell-1', revision: int = 1) -> SourceUnitRef:
    return SourceUnitRef(SourceUnitKind.NOTEBOOK_CELL, unit_id, revision, source_sha256(text))
```

Для чтения AST допускается короткий helper `walk(node)` на `dataclasses.fields`, обходящий generated nodes и tuples, без `span` и primitives; он не должен анализировать текст вместо проверяемого компилятора. Все BSL примеры — синтетические. Каждый task завершать отдельной проверенной дельтой; коммит делать только при выполнении утверждённого плана, с объяснением инварианта, без staging чужих untracked документов.

### Task 1: Один разбор и сохранение всех аргументных слотов

**Files:** Create `src/onec_runtime/bsl/compilation/cell/syntax.py`; Test `tests/unit/test_bsl_compiled_syntax.py`.

**Interfaces:**
- Consumes `PythonParserTarget.parse_tokens_ast(tokens, 'ЯчейкаНоутбука')`, `tokenize`, generated `NotebookCell`, `ArgumentList`, `OmittedArgument`.
- Produces `parse_notebook_syntax(parser: PythonParserTarget, source: str) -> tuple[NotebookCell, tuple[Token, ...]]`. Internal `_normalize_omitted_arguments(root: NotebookCell, tokens: tuple[Token, ...]) -> NotebookCell`. Никаких импортов `execution`, `SemanticNotebookLowerer` или Worker.

- [ ] **Step 1: RED — тесты `test_positional_slots_are_lossless` и `test_parse_uses_one_tokenization_and_one_entrypoint`.** Параметризовать `F(,A);`, `F(,);`, `F(A,,B);`, `F(A,);`, `F();`, плюс вложенный `F(G(,A), H());`; взять реальные `CallArguments` по AST и проверить соответственно `(omitted, expression)`, `(omitted, omitted)`, `(expression, omitted, expression)`, `(expression, omitted)`, `()`, внешний `(expression, expression)` и внутренний `(omitted, expression)`. У ведущего пропуска `span == SourceSpan(first_comma.start, first_comma.start)`, ширина нулевая. Spy `tokenize` и `parse_tokens_ast`, делегируя реальным функциям; на успешном смешанном исходнике счётчики `(1,1)`, entrypoint именно `ЯчейкаНоутбука`, tokens frozen tuple. Не заменять настоящую грамматику fake AST.
- [ ] **Step 2: Run:** `uv run python -m pytest tests/unit/test_bsl_compiled_syntax.py -q` — RED из-за отсутствия нового адаптера/нормализации, а не случайной ошибки фикстуры. В текущем generated AST для `F(,A)` теряется первый слот; для `F(,)` остаётся один `OmittedArgument`. Это подтверждено исследованием на e62a1f2.
- [ ] **Step 3: Implement.** Один `tuple(tokenize(source))`, один `parse_tokens_ast`. Нормализатор рассматривает весь immutable AST. Для `ArgumentList`, начало которого приходится на ведущую запятую, но первый `OmittedArgument` не отражает именно эту позицию, добавить `OmittedArgument(SourceSpan(comma.start, comma.start))` перед существующими `Items`. Для поиска использовать исходные tokens по span, а не split текста (запятые вложенных выражений и строк не принадлежат этому списку). Сохранить существующие классы и именованные поля, использовать `dataclasses.replace` только на изменённых узлах/предках; обход tuple/dataclass без изменения исходных объектов. Вложенные списки должны исправляться так же. `F()` остаётся `Items=None`, повторная нормализация уже исправленного узла не добавляет второй ведущий пропуск. Все ошибки исходного lexer/parser распространяются без подмены категории. Не регенерировать парсер и не изменять старых потребителей.
- [ ] **Step 4: Run:** `uv run python -m pytest tests/unit/test_bsl_compiled_syntax.py -q` — все тесты T1 проходят. Проверить, что legacy `tests/unit/test_bsl_lowering.py` не менялся и артефакт parser не в diff.
- [ ] **Step 5: Review & commit:** `git add src/onec_runtime/bsl/compilation/cell/syntax.py tests/unit/test_bsl_compiled_syntax.py; git commit -m "feat(bsl): retain one parsed cell and complete argument slots"`.

### Task 2: Pure mapped-проекции и immutable модель результата

**Files:** Create `src/onec_runtime/bsl/compilation/cell/compiled_cell.py`; Modify `src/onec_runtime/bsl/compilation/cell/syntax.py`, `src/onec_runtime/bsl/notebook_cells.py`; Test `tests/unit/test_bsl_compiled_syntax.py`; Regression `tests/unit/test_bsl_lowering.py`, `tests/unit/test_bsl_source_maps.py`.

**Interfaces:**
- Consumes T1 `parse_notebook_syntax`; existing `mapped_visible_source`, `SourceTransformBuilder`, `SourceArtifactKind`.
- Produce exact data classes §1 in `compiled_cell.py`. Internal `CellItem(ordinal: int, node: SyntaxNode, start: int, end: int)` (frozen, slots); `collect_cell_items(root: NotebookCell, tokens: tuple[Token, ...], source_length: int) -> tuple[CellItem, ...]`; `project_method(visible: MappedSource, item: CellItem, tokens: tuple[Token, ...]) -> MappedSource`; `project_body(visible: MappedSource, items: tuple[CellItem, ...], tokens: tuple[Token, ...]) -> MappedSource | None`; `project_worker_legacy(visible: MappedSource, items: tuple[CellItem, ...], tokens: tuple[Token, ...]) -> MappedSource | None`. Передавать неперемешанные method/body items в соответствующий helper. `CellItem` — внутреннее представление диапазона, не новая доменная сущность.

- [ ] **Step 1: RED — тест `test_mixed_projection_reuses_exact_origin_and_marks_join`.** Вход `X = 1;\nФункция F() Возврат 42; КонецФункции\nX = 1;`. Через T1 + `collect_cell_items` получить один `Method` и два `SimpleStatement`, `ordinals=(0,1,2)`. Построить `visible` с `ref(text)`, `project_body` и `project_method`. Для обоих вхождений `X` в теле: `map_offset(...).relation == EXACT`, `unit == source_ref`, `origin_span == SourceSpan(text.index('X'), text.index('X')+1)` и соответственно `text.rindex('X')`. На `len('X = 1;')` в проекции — `SYNTHETIC`, `synthetic_region == 'notebook_projection_join'`, `unit is None`. EOF тела соответствует `SourceSpan(len(text),len(text))`; EOF метода соответствует концу объявления, не всему документу. У вставленного ` Экспорт` `relation == SYNTHETIC`, видимый исходник неизменён. На границе двух сегментов выбирается правый непустой сегмент. Проверить leading `Для` не потерян в body-проекции.
- [ ] **Step 2: RED — тест `test_projection_preserves_unicode_crlf_and_empty`.** Исходник с CRLF и non-BMP внутри строки/комментария, например `X = "😀";\r\nФункция F() Возврат 1; КонецФункции\r\nY = X;`. `visible.text == text`, map на `Y` возвращает `SourceSpan(text.index('Y'), text.index('Y')+1)`; `LineIndex` и существующие map contracts работают в code points. Для `''`, `'// комментарий'`, `';;;'`: `collect_cell_items == ()`, `project_body == None`, `visible` остаётся полным; у пустого `visible.source_map.map_offset(0)` `origin_span == SourceSpan(0,0)`. Не требовать обратного отображения каждого символа исходника в body.
- [ ] **Step 3: Run:** `uv run python -m pytest tests/unit/test_bsl_compiled_syntax.py -q` — RED отсутствующих интерфейсов проекций, T1 зелёный.
- [ ] **Step 4: Implement.** Перенести существующий `_ProjectionItem`, сбор `root.Elements`, `_projection_start/end`, `_build_projection`, `_build_method_projection`, `_copy_method` из `notebook_cells.py` в слой pure projection; сохранить алгоритм `bisect_left`, разделители и синтетические region labels. Не конструировать WorkerExport здесь. Старый `split_notebook_cell` делегирует выделение/проекции, по-прежнему сам строит `exports`, дубли отдаёт прежним `ProtocolError`, возвращает прежний `NotebookCellProjection` и combined Worker. Для него сохранить старый parsing entrypoint/совместимость test doubles; не переключать его на новую модель. Новый компилят переиспользует оригинальные узлы и токены T1; у метода отдельная карта, без combined Worker. Реализовать data classes §1 с указанными полями; использовать `SourceRef = SourceUnitRef`, не копировать `MappedSource` реализацию; вычисляемые root metadata через `body.references`, без хранения дублирующего mutable списка. Для legacy переиспользовать pure helper без прямого импорта legacy WorkerExport в новую часть.
- [ ] **Step 5: Run:** `uv run python -m pytest tests/unit/test_bsl_compiled_syntax.py tests/unit/test_bsl_lowering.py tests/unit/test_bsl_source_maps.py -q` — T1/T2 и legacy projection/map tests проходят. Сопоставить существующее правило `_copy_method` и правильное исключение завершающего разделителя отдельного метода. Не исправлять unrelated legacy failures в этой задаче.
- [ ] **Step 6: Review & commit:** `git add src/onec_runtime/bsl/compilation/cell/compiled_cell.py src/onec_runtime/bsl/compilation/cell/syntax.py src/onec_runtime/bsl/notebook_cells.py tests/unit/test_bsl_compiled_syntax.py; git commit -m "refactor(bsl): share immutable mapped cell projections"`.

### Task 3: Лексические области, ссылки и статические метаданные

**Files:** Create `src/onec_runtime/bsl/static_analysis.py`; Test `tests/unit/test_bsl_static_analysis.py`. При выделении действительно общих функций допустимо Modify `src/onec_runtime/bsl/semantic_lowering.py` с прежней сигнатурой/поведением старых вызовов; не переписывать lowering.

**Interfaces:**
- Consumes T1/T2 AST, `Token`, `NameUse`, `CellItem`. Produce `collect_method_declarations(items: tuple[CellItem, ...], tokens: tuple[Token, ...]) -> tuple[tuple[CellItem, str, SourceSpan], ...]` (в исходном порядке; имя/точный span, duplicates error); `analyze_body(nodes: tuple[SyntaxNode, ...], tokens: tuple[Token, ...], cell_methods: frozenset[str]) -> tuple[NameUse, ...]`; `analyze_method(node: SyntaxNode, tokens: tuple[Token, ...], cell_methods: frozenset[str]) -> tuple[NameUse, ...]`. `cell_methods` содержит casefold имена текущих объявлений. `StaticCompilationError(code: str, span: SourceSpan, *, related_spans: tuple[SourceSpan, ...] = ())` — внутреннее типизированное исключение, сообщение не строится из пользовательского текста. Используется также T4.

- [ ] **Step 1: RED — `test_names_use_two_pass_cell_methods_and_lexical_scope`.** `F = 1; A = F; B = F(); Функция f() Возврат 2; КонецФункции` → для первого F `notebook_name/assign`, во втором `notebook_name/read`, у `F()` `cell_method/call`, метод один с исходным `f` и верным span. `Y = X; X = 1;` → оба вхождения X `notebook_name`, разный `use`. Две декларации `F`/`f` → `duplicate_method`, primary span второго имени, related span первого, а не заголовка. `X = Символы.ПС; Y = ВнешнееИмя.Поле;` → `platform_candidate/through` и `unbound/through`, не ошибка. `Результат=1; РезультатИнструкции=Результат;` → оба обычные notebook имена, source text не переписан.
- [ ] **Step 2: RED — `test_loop_bindings_do_not_leak_method_locals`.** `Счетчик = 7; Для Счетчик = 1 По 2 Цикл X = Счетчик; КонецЦикла; Z = Счетчик;` → четыре вхождения `Счетчик` (присваивание, переменная цикла как `assign`, чтение в цикле и после), все `notebook_name`; для `Для Каждого Элемент Из Коллекция Цикл X=Элемент; КонецЦикла; Y=Элемент;` первый `Элемент` `assign/notebook_name`. В `Функция F() Для Счетчик=1 По 2 Цикл X=Счетчик; КонецЦикла; Возврат Счетчик; КонецФункции` счётчик и X local, не в namespace тела. В методе параметр и явные `Перем` имеют приоритет. Сопоставить span переменной цикла с ID token, а не со всем `ForRangeStatement`.
- [ ] **Step 3: RED — `test_capture_references_and_potential_roots_are_not_execution_facts`.** `X = КонтекстОтладки.А; КонтекстОтладки.Б=1; КонтекстОтладки.б=2; КонтекстОтладки.М[0]=3; F(КонтекстОтладки.В);` → `debug_field` ссылки на А read, Б и б assign, М through, В read; derived roots `('Б',)` в исходном написании, requires true. `Если Ложь Тогда КонтекстОтладки.А=1; КонецЕсли;` → кандидат А, не факт. Комментарий/строка с псевдонимом → false. `Функция F(КонтекстОтладки) Возврат КонтекстОтладки.X; КонецФункции` → parameter/through, без внешнего требования. `Функция F() Возврат КонтекстОтладки.X; КонецФункции` → `debug_context_in_method` со span свободной ссылки; `F(КонтекстОтладки.X)` в теле допустимо/true. `Сообщить(F(), G(КонтекстОтладки.X));` и `Message(F(), G());` → оба аргумента и оба вызова, `requires_debug_context=True` для первого; при наличии одноимённой функции вызов связывается с `cell_method`, не специальным перехватчиком.
- [ ] **Step 4: Run:** `uv run python -m pytest tests/unit/test_bsl_static_analysis.py -q` — RED отсутствующего analyzer/контрактов. Убедиться, что фикстуры используют настоящий normalized AST T1, а не строки, подобранные под реализацию анализа.
- [ ] **Step 5: Implement.** Двухпроходно: сначала собрать декларации и определить casefold имена/точные токены в заголовке каждого метода; затем отдельно собрать лексические bindings. Для тела прямое присваивание и переменная верхнего цикла объявляют notebook-имя для всего тела (кроме резервных runtime namespaces, которые валидируются T4). Для метода сначала параметры, явные локальные объявления и implicit bare assignments/loop variables по существующему алгоритму `_method_implicit_locals`; не переносить notebook assignments из тела в его locals и наоборот. Лексически незатенённый прямой `F()` к объявлению текущей ячейки → `cell_method`, включая forward/mutual calls; `F` как значение и `F()` как вызов могут иметь разные bindings. При отсутствии локального binding — известный платформенный кандидат либо `unbound`; не запрашивать `_initial_context`/`_exports`. Зарезервированные runtime namespaces не становятся notebook variables. Глубокий обход AST учитывает выражения индексов, все аргументы, условия, вложенные вызовы; `AccessChain` классифицируется один раз как корень (member name не отдельное свободное имя). Для `КонтекстОтладки` при незатенённом употреблении в теле: first `MemberAccess` без call — `debug_field` с span/name первого поля; прямой target с одним MemberAccess → assign, вложенное обращение → through, прямое чтение → read. Свободное специальное обращение внутри метода → error; локальный/параметр shadowing не изменять. Некорректные формы валидирует T4; работаем с AST и исходными tokens, не сгенерированным текстом. `ForRangeStatement`/`ForEachStatement.Variable` — строковое поле; получить точный token в заголовке по span и синтаксической позиции. `NameUse` сохраняет все вхождения, сорт по `span.start,end` детерминирован, casefold только при сравнениях/unique roots. `F()`/`Метод`/`Сообщить` не вызываются и не переписываются. Не проверять reachable branch, типы, существование поля кадра или арность.
- [ ] **Step 6: Run:** `uv run python -m pytest tests/unit/test_bsl_static_analysis.py tests/unit/test_bsl_compiled_syntax.py -q` — новые semantic tests проходят. При выделении общего helper дополнительно `uv run python -m pytest tests/unit/test_bsl_semantic_lowering.py -q` — прежняя семантика legacy полностью сохранена.
- [ ] **Step 7: Review & commit:** stage only new static analysis and its tests/explicit shared helper, `git commit -m "feat(bsl): classify static notebook and frame references"`.

### Task 4: Снимок-независимая статическая валидация

**Files:** Create `src/onec_runtime/bsl/static_validation.py`; Test `tests/unit/test_bsl_static_analysis.py`; optional shared pure helper extraction in `src/onec_runtime/bsl/semantic_lowering.py` without changing legacy output.

**Interfaces:** Consumes `StaticCompilationError`, `CellItem`, original AST/tokens T3. Produces `validate_static_body(nodes: tuple[SyntaxNode, ...], tokens: tuple[Token, ...]) -> None` (raises typed static error) and its private `_validate_debug_shape(node: SyntaxNode, *, is_assignment: bool) -> None`. T5 runs this validation before `analyze_body`, so T3 is not dependent on a later task. Method context rule remains in `analyze_method`. Static body validators do not depend on live catalog/aliases. For compatibility reuse error codes §1.

- [ ] **Step 1: RED — `test_static_context_shape_guards_and_dynamic_execution`.** Parametrize source/error: `X = КонтекстОтладки;` → `bare_capture_namespace`; `X=КонтекстОтладки[0];` → `capture_root_shape`; `КонтекстОтладки=1;` → `reserved_runtime_namespace`; `X=e1cRuntimeКонтекст.КонтекстОтладки.A;` and literal indexed equivalent → `capture_namespace_alias` (both read and assignment, mixed case); `X=1; Выполнить(Код);` → `context_protocol_dynamic_execution`; `X;` → `bare_access_chain_statement`. Error spans must bound offending source including actual alias/member/statement, not a generated wrapper. The known legal `X=КонтекстОтладки.А;`, `КонтекстОтладки.А=1;`, `X=e1cRuntimeКонтекст.ОбычноеПоле;`, `e1cRuntimeКонтекст.Вставить("ОбычноеПоле",1);` remain statically valid. Include one multi-argument `ВызватьИсключение(...)` with invalid postfix or tail borrowed from existing `test_multi_argument_raise_rejects_postfix_and_tail_continuations` → `raise_continuation`, ordinary call arity unaffected.
- [ ] **Step 2: RED — `test_static_service_context_protocol_is_checked_without_session_snapshot`.** Cases based on existing tests: direct assignment/loop rebinding reserved kernel namespace, `__OnecPinnedWorkerGeneration` use → `reserved_worker_protocol_local`; `e1cRuntimeКонтекст.RuntimeWorkerActiveGeneration=1;` and dynamic key mutation on known context receiver → `reserved_worker_protocol_member`; passing/storing bare service context (`X=e1cRuntimeКонтекст;`, `F(e1cRuntimeКонтекст);`, ternary choosing it) → `context_alias_escape` (or reserved namespace if direct rebind), while ordinary nested member/value use is valid. `X=НеизвестныйПсевдоним.Поле;` without proof of alias in current source → no error. Preserve restrictions for mutating Context-protocol reserved members by known insert/delete methods; for direct recognized frame alias via literal key, reject across registries, not only assignment. Input nested second argument to a call can carry a prohibited access: no skipping argument traversal.
- [ ] **Step 3: Run:** `uv run python -m pytest tests/unit/test_bsl_static_analysis.py -q` — RED for missing pure guards; valid source/reference cases remain green.
- [ ] **Step 4: Implement.** Extract/reuse pure parts of existing `_require_capture_namespace` (remove only route check), `_validate_raise_statement`, `_reject_reserved_worker_local`, `_is_context_capture_alias`, `_expression_may_be_context`, reserved key/method predicates. Use original tokens to recognize a literal string key (decode doubled quotes and compare `casefold`), not re-tokenization per fragment. D14 includes both direct dot and recognized literal indexed key referring to `КонтекстОтладки`; recognized direct get/property calls targeting this reserved key follow the same explicit-access rule. Do not claim proof for arbitrary dynamic expressions or alias from another cell. Static checks for service-register reserved mutation and alias escape are in top-level body, matching legacy lexical scope; additional validation of methods is the accepted free frame rule, not a broad new ban on valid methods. Top-level all ordinary variables are notebook bindings (no local loop alias now), so storing bare service context in ordinary root is already an escape; prohibit that/opaque argument passing and known forbidden mutations. Preserve existing alias-flow checker for legacy binding, including history, goto/loop fixed points and taint from other cells; do NOT pass fabricated empty `_module_context_aliases` to the old lowerer as a substitute for static validation. If sharing the pure predicates, keep old `SemanticLoweringError` translation and run legacy suite. `Выполнить`/invalid `ВызватьИсключение` continuation are language-form rules, not checking callable arity. No runtime effects, no expression evaluation, no static inference of actual BSL values.
- [ ] **Step 5: Run:** `uv run python -m pytest tests/unit/test_bsl_static_analysis.py tests/unit/test_bsl_semantic_lowering.py -q`. New frame/guard tests and prior lowering protection contracts pass. No unrelated generated/parser/runtime changes.
- [ ] **Step 6: Review & commit:** stage only actual validation/helper files and tests; `git commit -m "feat(bsl): validate static frame and context rules"`.

### Task 5: Публичная компиляция, диагностика и итоговый offline gate

**Files:** Create `src/onec_runtime/bsl/compilation/cell/compiler.py`, `tests/unit/test_bsl_compiler.py`. Modify only T1–T4 modules if integration reveals a contract mismatch. No adapter/runtime changes.

**Interfaces:** Consumes all contracts in T1–T4. Produces `BslCompiler()` with exactly `compile(source: str, source_ref: SourceRef) -> CompiledCell | CompilationDiagnostic`; construction loads packaged parser prototype internally, each call gets `new_instance()`, no public parser/profile/session parameter. Import data model types from `compiled_cell.py`. Internal diagnostic translation accepts `SourceRef`, known lex/parse/static error, returns one safe diagnostic. No catch-all converting arbitrary exceptions to BSL ошибки.

- [ ] **Step 1: RED — `test_compile_four_forms_with_correct_artifacts_and_identity`.** Parameterized real compiler: `''`, `'// комментарий'`, `';;;'` → `CompiledCell`, `declarations==()`, `body is None`, `requires_debug_context is False`, roots `()`, exact `visible.text`. `X=1;` → body one node, no declarations; method-only → `body is None`, `MethodDecl.name`/span expected; `X=F(); Функция F() Возврат 42; КонецФункции Y=X;` → one declaration and two body nodes, exact original text and maps, call F `cell_method`. On first mixed call use source refs for all map units; `len(tokens)` matches exact lexer stream (tokenization spy, not relexing production). Use one exact public interface, not `prepare_bsl` / RDBG.
- [ ] **Step 2: RED — `test_static_diagnostic_is_exact_and_safe` and `test_invalid_source_ref_is_api_error_not_bsl_diagnostic`.** Mixed valid method with unclosed body or `Выполнить(Код);` → `CompilationDiagnostic`, no `CompiledCell`; duplicate across case primary span on second, related span first; free context in method stage `static`. Lex/parse use actual malformed source including a synthetic marker `PRIVATE_DIAGNOSTIC_MARKER`, assert code/stage/span within original length, `source_ref` exact, safe `.message` and `repr` do not include marker, raw source/path/traceback. For wrong hash use `ref('X=1;')` with `'X=2;'`; assert `ValueError` before parse (spy count zero). Inject an internal sentinel exception from `parse_tokens_ast`, assert it propagates, not `CompilationDiagnostic`. Test malformed missing token/EOF with trailing comment preserves existing parser source span, does not invent out-of-bounds coordinates. `Сообщить(1,2,3);` → successful compile, unchanged 3 argument slots, independently of downstream arity. User-visible `Результат` ordinary `notebook_name` on both names, no special service channel field.
- [ ] **Step 3: RED — `test_provenance_and_immutability_survive_other_compiles` and `test_compiler_never_reuses_mutable_cursor`.** Compile identical text from two books with same cell component but different opaque `unit_id`, then revisions `1/2/3` of one source with texts `A/B/A`. Assert map-unit and span point only to presented ref; first and third equal hash but distinct `source_ref`. Snapshot first's source/maps AST fields/ref tuples, compile a different or erroneous source, check unchanged; try replacing data fields → frozen error; recursively verify nested AST dataclasses frozen, tuple children, known immutable leaves, no lexer list or parser object. Run two calls with `ThreadPoolExecutor` on the same facade, spy `new_instance`/`parse_tokens_ast` to show separate cursor ids and one parse per call. Repeatedly read first `.body.nodes`, maps, `.requires_debug_context`, roots, hand it to two local consumers with different hypothetical binding inputs; assert parse counter unchanged. No requirement to run physical MAIN/CAPTURE or to construct cache in this test. `repr(compiled)`/parts no raw source.
- [ ] **Step 4: Run:** `uv run python -m pytest tests/unit/test_bsl_compiler.py -q` — RED for missing facade, expected contract failure. Existing T1–T4 remain green.
- [ ] **Step 5: Implement.** Sequence: exact input validation `mapped_visible_source(source, source_ref)`; `parse_notebook_syntax(self._parser.new_instance(), source)`; collect items; derive method name/span catalogue; `validate_static_body`; `analyze_method` for each declaration in source order; `analyze_body`; build each mapped part via T2; create `CompiledCell` with original tokens and `visible`. Return the first error in the agreed deterministic phase order (§1), not by nondeterministic iteration or by gathering all errors. `CompilationDiagnostic` from lex/parse/static exceptions only with safe messages; `ValueError` for input digest mismatch and internal exceptions propagate. Preflight all source language errors before returning any partial artifact. Construction of `BslCompiler` loads one packaged parser prototype inside; `new_instance()` per compile avoids sharing mutable cursor, not per token. Caches, version ids, route policies, result channels, live Worker, namespace binding and actual execution are absent. Do not expose mode-based overloads. Keep `MappedSource` source authority and single source identity checked.
- [ ] **Step 6: Focused gate:**

  ```powershell
  uv run python -m pytest tests/unit/test_bsl_compiled_syntax.py tests/unit/test_bsl_static_analysis.py tests/unit/test_bsl_compiler.py -q
  uv run python -m pytest tests/unit/test_bsl_lowering.py tests/unit/test_bsl_source_maps.py tests/unit/test_bsl_semantic_lowering.py tests/unit/test_product_ast_notebook_integration.py tests/unit/test_notebook_methods.py tests/unit/test_cell_execution_pipeline_prepared.py -q
  ```

  Expected: new compiler tests and all selected legacy regression cases pass; if legacy gate reports an already existing failure, reproduce/isolate and report it separately, do not label it PASS or silently change behavior to get green. This preserves the old path until a separate migration.
- [ ] **Step 7: Offline gate and review:** `uv run python -m pytest tests/unit -q`. Report exact pass/fail/skip counts, prior baseline Windows handle-count failure may be intermittent; report current result, and any isolated repeat distinctly. Confirm git diff contains only allowed static files/tests, no generated parser artifact, no adapters, no reference to real source identities, no live 1С. Inspect dependency direction of new modules (`source_maps`, lexer, parser target, generated AST, `platform_globals`; legacy compatibility wrapper goes toward pure helpers). Review against all SC01–SC10 and check one useful test per `Review Focus` item, no redundant golden copies of legacy implementation.
- [ ] **Step 8: Commit after review:** `git add src/onec_runtime/bsl/compilation/cell/compiler.py tests/unit/test_bsl_compiler.py` plus only intentional T1–T4 fixes; `git commit -m "feat(bsl): expose route-independent static cell compilation"`. Do not switch `RuntimeSession` to it in this plan. Release/merge/live gates belong to later scope.

## 4. Отчёт о готовности этапа и граница следующего

Результат этапа — новый локальный, проверяемый интерфейс компилятора, который могут использовать тестовые потребители без живой 1С. Готовность: реализация/все новые SC-проверки + фактический legacy focused и offline gate, самостоятельная проверка карты для каждой проекции и неизменяемости графа, явно заявленные ограничения. Отдельно в отчёте перечислить, какие legacy контракты сохранены, какие согласованные семантические поля уже выражены новым компилятом, но ещё не реализуют физическое исполнение (D9/D15/счётчики/writeback). Новая статическая проверка не доказывает публикацию Worker или выполнение BSL. Следующего потребителя проектируют только от этого контракта; будущий кеш фасада применяет полный SourceRef, будущий binding использует AST/refs/tokens и не должен повторно разбирать исходник. C04, RuntimeReply.result и все RDBG/Stop/lease/MCP решения вне задач T1–T5.

## 5. Самопроверка плана для согласования

- Полнота: спецификация форм результата, лексических областей, frame metadata, обычных имён, аргументов, диагностики, provenance, карт и переиспользования покрыта SC01–SC10. Существующий pure parser, maps и алгоритмы проекций переиспользуются явно. Новые типы и их поля описаны до задач. Нет проверки неутверждённых контрактов исполнения в статическом плане.
- Решения плана, подлежащие ревью: одна основная диагностика; доступный tuple исходных токенов; адаптер ведущего пустого аргумента вместо правки grammar в этом срезе; точный предел static Context validation без history/alias binding. Эти детали нельзя считать выполненным кодом. Если ревью выявит существенное противоречие, изменить план до TDD, не расширять scope импровизацией.
- Полезность тестов: каждый тест либо ловит наблюдаемую семантическую потерю, либо гарантирует provenance/неизменяемость, либо проверяет сохранение legacy при выделении reusable helper. Тестовый контроль разбора ограничен существенным одноразовым входом, не фиксирует внутреннюю структуру всех функций. Карты проверяются по значениям координат, не по размеру/репрезентации всех служебных полей. На физическую семантику BSL, арность, writeback и hot reload здесь не делаются утверждения.
