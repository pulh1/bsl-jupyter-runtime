from tools.support.corpus import preprocess_server_source


def test_removes_hash_and_ampersand_lines_and_preserves_line_count() -> None:
    source = (
        "#Область Проверка\n"
        "#Если Сервер И НЕ Клиент Тогда\n"
        "&НаСервере\n"
        "Сторона = \"Сервер\";\n"
        "#ИначеЕсли Клиент Тогда\n"
        "Сторона = \"Клиент\";\n"
        "#Иначе\n"
        "Сторона = \"Другая\";\n"
        "#КонецЕсли\n"
        "#КонецОбласти\n"
        "#Использовать \"ОбщаяБиблиотека\"\n"
    )
    effective = preprocess_server_source(source)

    assert 'Сторона = "Сервер";' in effective
    assert 'Сторона = "Клиент";' in effective
    assert 'Сторона = "Другая";' in effective
    assert not any(
        line.lstrip().startswith(("#", "&")) for line in effective.splitlines()
    )
    assert len(effective.splitlines()) == len(source.splitlines())
