"""Instance-local environment used by the static notebook method emitter."""


def notebook_header() -> str:
    """The execution owner supplies live variables, pinned receivers and a message buffer."""
    return """Перем __Jupyter1C_Переменные;
Перем __Jupyter1C_Получатели;
Перем __Jupyter1C_Сообщения;
Перем __Jupyter1C_Окружение;

Процедура __Jupyter1C_ВойтиВОкружение(Знач __Jupyter1C_ID, Знач __Jupyter1C_НовыеПеременные,
        Знач __Jupyter1C_НовыеПолучатели, Знач __Jupyter1C_НовыйБуфер) Экспорт
    __Jupyter1C_Окружение = Новый Структура("ID,Переменные,Получатели,Сообщения,Предыдущее",
        __Jupyter1C_ID, __Jupyter1C_Переменные, __Jupyter1C_Получатели,
        __Jupyter1C_Сообщения, __Jupyter1C_Окружение);
    __Jupyter1C_Переменные = __Jupyter1C_НовыеПеременные;
    __Jupyter1C_Получатели = __Jupyter1C_НовыеПолучатели;
    __Jupyter1C_Сообщения = __Jupyter1C_НовыйБуфер;
КонецПроцедуры

Процедура __Jupyter1C_ВыйтиИзОкружения(Знач __Jupyter1C_ID) Экспорт
    Если __Jupyter1C_Окружение = Неопределено Или __Jupyter1C_Окружение.ID <> __Jupyter1C_ID Тогда
        ВызватьИсключение "Нарушен порядок выхода из окружения Worker";
    КонецЕсли;
    __Jupyter1C_Переменные = __Jupyter1C_Окружение.Переменные;
    __Jupyter1C_Получатели = __Jupyter1C_Окружение.Получатели;
    __Jupyter1C_Сообщения = __Jupyter1C_Окружение.Сообщения;
    __Jupyter1C_Окружение = __Jupyter1C_Окружение.Предыдущее;
КонецПроцедуры

Функция __Jupyter1C_ГлобальныйКонтекст(__Jupyter1C_Имя)
    Возврат Вычислить(__Jupyter1C_Имя);
КонецФункции

Функция __Jupyter1C_ПолучитьКорень(__Jupyter1C_Имя)
    Если __Jupyter1C_Переменные.Свойство(__Jupyter1C_Имя) Тогда
        Возврат __Jupyter1C_Переменные[__Jupyter1C_Имя];
    КонецЕсли;
    Возврат __Jupyter1C_ГлобальныйКонтекст(__Jupyter1C_Имя);
КонецФункции

Функция __Jupyter1C_ПолучитьПолучатель(__Jupyter1C_Имя)
    Если __Jupyter1C_Переменные.Свойство(__Jupyter1C_Имя) Тогда
        Возврат __Jupyter1C_Переменные[__Jupyter1C_Имя];
    КонецЕсли;
    Если __Jupyter1C_Получатели.Свойство(__Jupyter1C_Имя) Тогда
        Возврат __Jupyter1C_Получатели[__Jupyter1C_Имя];
    КонецЕсли;
    Возврат __Jupyter1C_ГлобальныйКонтекст(__Jupyter1C_Имя);
КонецФункции

Процедура __Jupyter1C_Сообщить(__Jupyter1C_Текст, __Jupyter1C_Статус = Неопределено)
    RuntimeKernelServer.ДобавитьСообщение(__Jupyter1C_Сообщения, __Jupyter1C_Текст, __Jupyter1C_Статус);
КонецПроцедуры

"""
