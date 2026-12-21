from __future__ import annotations

from dataclasses import fields, is_dataclass
from hashlib import sha256
import os
from pathlib import Path

import pytest

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime.bsl.language.parser_target import BslParseError, PythonParserTarget
from onec_runtime_build.parser_target_development import build_combined_development_target


WORKSPACE = Path(__file__).parents[2]
COMBINED = WORKSPACE / "grammar" / "bsl-server-strict.grammar"
FULL_ARTIFACT = (
    WORKSPACE / "src" / "onec_runtime" / "bsl" / "language" / "generated_semantic_parser.py"
)
COMBINED_ARTIFACT_SHA256 = "222d9a775dd5f054b4f2316493a2b73d84c209dd4da9ce29794783729e2209c6"
POSITIVE_FULL_AST_SOURCES = (
    (
        "grouped-new-and-ternary",
        "Ст = (Новый Структура); Значение = ?(Флаг, Ст, Запас).Поле;",
    ),
    (
        "basic-dependencies",
        "Перем Модульная Экспорт;\n"
        "Функция Проверить(Знач Параметр) Экспорт\n"
        "    Перем Локальная;\n"
        "    Локальная = КадровыйУчет.Рассчитать(Параметр);\n"
        "    Возврат ОбщегоНазначения.Значение(Локальная);\n"
        "КонецФункции",
    ),
    (
        "directives-loops-implicit-local",
        "#Если Сервер Тогда\r\n"
        "&НаСервере\r\n"
        "Процедура Обход()\r\n"
        "    Для Каждого Элемент Из КадровыйУчет.Получить() Цикл\r\n"
        "        НоваяЛокальная = Элемент;\r\n"
        "    КонецЦикла;\r\n"
        "КонецПроцедуры\r\n"
        "#КонецЕсли",
    ),
    (
        "internal-and-platform-shadowing",
        "Процедура Внутренний()\n"
        "КонецПроцедуры\n"
        "Процедура Вызов()\n"
        "    Внутренний();\n"
        "    Метаданные.Найти();\n"
        "    Результат = КадровыйУчет.Получить();\n"
        "КонецПроцедуры",
    ),
)
NEGATIVE_FULL_AST_SOURCES = (
    "Ст = Новый (Структура()).Поле;",
    "Ст = (?(Флаг, А, Б)).Поле;",
    "Процедура P( КонецПроцедуры",
    "Процедура P()\nF(X;\nКонецПроцедуры",
    "Процедура P()\nX.;\nКонецПроцедуры",
    "Процедура P()\nX = ;\nКонецПроцедуры",
    "Процедура P()\nX..Y();\nКонецПроцедуры",
    "Процедура P()\nX[Y()];\nКонецПроцедуры",
)


def _current_parsergen_source() -> Path:
    configured = os.environ.get("ONEC_PARSERGEN_SRC")
    source = (
        Path(configured).resolve()
        if configured
        else Path(__file__).parents[2] / "tests" / "fixtures" / "parsergen" / "src"
    )
    if not (source / "parsergen" / "__init__.py").is_file():
        pytest.fail("parsergen source tree is missing or invalid")
    return source


def _ast_snapshot(value: object) -> object:
    """Compare AST node names, field order, values and all nested SourceSpans."""
    if is_dataclass(value) and not isinstance(value, type):
        return (
            type(value).__name__,
            tuple(
                (field.name, _ast_snapshot(getattr(value, field.name)))
                for field in fields(value)
            ),
        )
    if isinstance(value, tuple):
        return ("tuple", tuple(_ast_snapshot(item) for item in value))
    return ("scalar", type(value).__name__, value)


def _error_snapshot(target: PythonParserTarget, source: str) -> tuple[object, ...]:
    with pytest.raises(BslParseError) as caught:
        target.parse_tokens_ast(tokenize(source), "Модуль")

    error = caught.value
    generated_error = error.__cause__
    assert generated_error is not None
    return (
        type(error).__name__,
        error.args,
        error.code,
        error.span,
        type(generated_error).__name__,
        generated_error.args,
        generated_error.actual,
        generated_error.expected,
    )


def test_committed_combined_artifact_has_the_recorded_sha256() -> None:
    assert sha256(FULL_ARTIFACT.read_bytes()).hexdigest() == COMBINED_ARTIFACT_SHA256


@pytest.fixture(scope="module")
def fresh_combined_target() -> PythonParserTarget:
    development = build_combined_development_target(COMBINED, _current_parsergen_source())
    assert len(development.manifest.production_names) == 70
    assert len(development.parser_ir.productions) == 70
    return development.generated_target()


@pytest.fixture(scope="module")
def committed_target() -> PythonParserTarget:
    return PythonParserTarget.from_generated()


@pytest.mark.parametrize(
    ("case_name", "source"),
    tuple(case for case in POSITIVE_FULL_AST_SOURCES if not case[1].startswith("#")),
    ids=[
        case_name
        for case_name, source in POSITIVE_FULL_AST_SOURCES
        if not source.startswith("#")
    ],
)
def test_combined_parser_preserves_ast_field_and_span_parity(
    case_name: str,
    source: str,
    fresh_combined_target: PythonParserTarget,
    committed_target: PythonParserTarget,
) -> None:
    """Current generator and committed parser agree on AST fields and offsets."""
    assert case_name
    assert _ast_snapshot(fresh_combined_target.parse_tokens_ast(tokenize(source), "Модуль")) == (
        _ast_snapshot(committed_target.parse_tokens_ast(tokenize(source), "Модуль"))
    )


@pytest.mark.parametrize("source", NEGATIVE_FULL_AST_SOURCES)
def test_combined_parser_preserves_parse_error_parity(
    source: str,
    fresh_combined_target: PythonParserTarget,
    committed_target: PythonParserTarget,
) -> None:
    """Current generator and committed parser agree on parse diagnostics."""
    assert _error_snapshot(fresh_combined_target, source) == _error_snapshot(
        committed_target,
        source,
    )
