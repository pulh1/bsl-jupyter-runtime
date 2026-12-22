import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

import pytest

from onec_runtime.bsl.language.lexer import tokenize
from onec_runtime_build.parser_target_development import (
    DevelopmentParserTarget,
    build_combined_development_target,
)


WORKSPACE = Path(__file__).parents[2]
COMBINED_GRAMMAR = WORKSPACE / "grammar" / "bsl-server-strict.grammar"
PARSERGEN_SRC = Path(os.environ.get(
    "ONEC_PARSERGEN_SRC", str(WORKSPACE / "tests" / "fixtures" / "parsergen" / "src")
))
VISIBLE_CAPTURE_CELL = (
    'КонтекстОтладки.Результат.Добавить("ИзИнструкции");\n'
    "КоличествоПосле = КонтекстОтладки.Результат.Количество();\n"
    "РезультатИнструкции = КоличествоПосле;"
)


def _development_target() -> DevelopmentParserTarget:
    return build_combined_development_target(COMBINED_GRAMMAR, PARSERGEN_SRC)


def test_lexer_normalizes_keywords_but_not_members() -> None:
    tokens = tokenize("Если Расчет.Если Тогда НДФЛ = 1; КонецЕсли;")

    assert [token.type for token in tokens] == [
        "ЕСЛИ", "ID", ".", "ID", "ТОГДА", "ID", "=", "NUMBER", ";", "КОНЕЦЕСЛИ", ";"
    ]


def test_loads_strict_grammar_and_parses_capture_cell_and_procedure_module() -> None:
    if not COMBINED_GRAMMAR.is_file() or not PARSERGEN_SRC.is_dir():
        pytest.skip("local grammar and QueryConsole1C parsergen are required")

    development = _development_target()
    target = development.generated_target()

    target.parse_tokens_ast(tokenize(VISIBLE_CAPTURE_CELL), "БлокНоутбука")
    target.parse_tokens_ast(
        tokenize(
            "Процедура ПроверитьКонтекст() Экспорт\n"
            "Результат = КонтекстОтладки.Результат.Количество();\n"
            "КонецПроцедуры"
        ),
        "Модуль",
    )
    assert development.manifest.grammar_source_sha256 == sha256(
        COMBINED_GRAMMAR.read_bytes()
    ).hexdigest()
    assert development.manifest.parsergen_package_sha256 == (
        "590134de58b97de2591db3238c67b2ecee9732bc1e444e3e63fe997995d105c6"
    )
    assert development.generated_source is not None
    assert development.manifest.lookahead == 2
    assert development.validation_warnings == ()
    assert 'PARSERGEN_BACKEND_ID = "python-semantic-direct-v1"' in development.generated_source
    assert "PRODUCTIONS =" not in development.generated_source
    assert "class _Frame" not in development.generated_source
    assert development.parser_ir is not None


def test_strict_grammar_is_ll2_and_accepts_real_zup_compatibility_cases() -> None:
    if not PARSERGEN_SRC.is_dir():
        pytest.skip("local QueryConsole1C parsergen is required")

    development = _development_target()
    target = development.generated_target()

    real_zup_cases = (
        # A final semicolon before a block boundary is optional in real modules.
        "Если Истина Тогда\nРезультат = 1\nКонецЕсли;",
        "Функция ПолучитьРезультат()\nВозврат 1\nКонецФункции",
        # A method header may carry a semicolon.
        "Процедура Обработать();\nРезультат = 1;\nКонецПроцедуры",
        # Empty statements occur in platform-accepted source.
        "Результат = 1;;Результат = 2;",
        # The extended raise form accepts multiple actual parameters.
        'ВызватьИсключение("Ошибка", КатегорияОшибки, 1);',
    )
    for source in real_zup_cases:
        target.parse_tokens_ast(tokenize(source), "Модуль")

    assert development.manifest.lookahead == 2


def test_python_target_parses_large_realistic_module_without_leaking_recursion_limit() -> None:
    if not PARSERGEN_SRC.is_dir():
        pytest.skip("local QueryConsole1C parsergen is required")

    development = _development_target()
    target = development.generated_target()
    source = "\n".join(
        f"Результат{number} = {number};" for number in range(1_200)
    )
    original_limit = sys.getrecursionlimit()

    target.parse_tokens_ast(tokenize(source), "Модуль")

    assert sys.getrecursionlimit() == original_limit


def test_generated_and_interpreted_targets_accept_the_same_token_stream() -> None:
    if not PARSERGEN_SRC.is_dir():
        pytest.skip("local QueryConsole1C parsergen is required")

    development = _development_target()
    target = development.generated_target()
    tokens = tokenize("Результат = 1;")

    target.parse_tokens_ast(tokens, "Модуль")
    development.recognize_tokens_interpreted(tokens, "Модуль")
    development.parse_tokens_interpreted(tokens, "Модуль")


def test_grammar_spike_writes_utf8_when_console_encoding_is_cp1252(tmp_path: Path) -> None:
    if not COMBINED_GRAMMAR.is_file() or not PARSERGEN_SRC.is_dir():
        pytest.skip("local grammar and QueryConsole1C parsergen are required")
    output = tmp_path / "grammar-result.json"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(WORKSPACE / "src")
    environment["PYTHONIOENCODING"] = "cp1252"

    completed = subprocess.run(
        [
            sys.executable,
            str(WORKSPACE / "tools" / "grammar_spike.py"),
            "--grammar",
            str(WORKSPACE / "grammar" / "bsl-server-strict.grammar"),
            "--parsergen-src",
            str(PARSERGEN_SRC),
            "--output",
            str(output),
        ],
        cwd=WORKSPACE,
        env=environment,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
    assert '"status": "PASS"' in output.read_text(encoding="utf-8")
    assert "БлокНоутбука" in completed.stdout.decode("utf-8")


@pytest.mark.parametrize(
    "tool",
    (
        "grammar_spike.py",
        "grammar_corpus_spike.py",
        "grammar_parser_benchmark.py",
    ),
)
def test_combined_development_tool_clis_accept_only_combined_grammar(
    tool: str,
) -> None:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(WORKSPACE / "src")

    completed = subprocess.run(
        [sys.executable, str(WORKSPACE / "tools" / tool), "--help"],
        cwd=WORKSPACE,
        env=environment,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr.decode(
        "utf-8",
        errors="replace",
    )
    help_text = completed.stdout.decode("utf-8")
    assert "--grammar" in help_text
    assert "--syntax" not in help_text
    assert "--full-profile" not in help_text
