"""Совпадение имени из манифеста и редакции. Имена папок учитывают регистр."""

from typing import NamedTuple


class Product(NamedTuple):
    title: str
    folder: str
    api: str = ""
    catalog: str = ""


# Код API добавляется после проверки цепочки и templatePath. Каталог полных
# поставок независим от API обновлений. Папку существующей установки не меняем.
PRODUCTS = {
    ("БухгалтерияПредприятия", "3.0"):
        Product("Бухгалтерия предприятия ПРОФ", "Accounting", "Accounting", "Accounting30"),
    ("БухгалтерияПредприятияБазовая", "3.0"):
        Product("Бухгалтерия предприятия Базовая", "AccountingBase", "AccountingBase", "AccountingBase30"),
    ("БухгалтерияПредприятияКОРП", "3.0"):
        Product("Бухгалтерия предприятия КОРП", "AccountingCorp", "AccountingCorp", "AccountingCorp30"),
    ("ЗарплатаИУправлениеПерсоналом", "3.1"):
        Product("Зарплата и управление персоналом", "HRM", "HRM", "HRM30"),
    ("УправлениеТорговлей", "11.5"):
        Product("Управление торговлей", "Trade", "Trade", "Trade110"),
    ("УправлениеНебольшойФирмой", "3.0"):
        Product("Управление нашей фирмой", "smallbusiness", "SmallBusiness", "SmallBusiness30"),
    ("ДокументооборотКорп", "2.1"):
        Product("Документооборот КОРП", "DocMngCorp", "DocMngCorp", "DocMngCorp"),
    ("ДокументооборотКОРП", "3.0"):
        Product("Документооборот КОРП", "DocMngCorp3", "DocMngCorp", "DocMngCorp30"),
    ("УправлениеПредприятием", "2.5"):
        Product("ERP Управление предприятием", "Enterprise20", "Enterprise20", "EnterpriseERP20"),
    ("Архив", "1.0"):
        Product("Архив", "Archive", "Archive", "Archive"),
    ("КомплекснаяАвтоматизация", "2.5"):
        Product("Комплексная автоматизация", "ARAutomation20", catalog="ARAutomation20"),
    ("Договоры", "1.0"): Product("Договоры ПРОФ", "ContractsProf", "Contracts", "Contracts"),
    ("КонвертацияДанныхРедакция21", "2.1"): Product("Конвертация данных", "Conversion", catalog="Conversion"),
    ("БиблиотекаИнтеграцииС1СДокументооборотом", "1.1"):
        Product("Библиотека интеграции с 1С Документооборотом", "DMIL", catalog="DMIL"),
    ("ДемонстрационнаяКонфигурацияМобильногоПриложения", "1.0"):
        Product("Демонстрационная конфигурация мобильного приложения", "Platform8DemoMA"),
    ("ДемонстрационноеПриложение", "1.0"):
        Product("Демонстрационное приложение", "Platform8Demo"),
}
for edition in ("2.3", "3.1", "3.2"):
    PRODUCTS["БиблиотекаСтандартныхПодсистем", edition] = Product(
        "Библиотека стандартных подсистем", "SSL", catalog="SSL" + edition.replace(".", ""))

# Одному коду обновления могут соответствовать разные каталоги по редакциям.
BY_EDITION = {(product.api, edition): product
              for (_, edition), product in PRODUCTS.items() if product.api}
BY_API = {key: value for (key, _), value in BY_EDITION.items()
          if sum(code == key for code, _ in BY_EDITION) == 1}


def identify(name, version):
    parts = str(version or "").split(".")
    if len(parts) not in (3, 4) or not all(part.isdecimal() for part in parts):
        return None
    return PRODUCTS.get((str(name or "").strip(), ".".join(parts[:2])))


def storage_folder(program, version=""):
    product = BY_API.get(program)
    if not product and any(code == program for code, _ in BY_EDITION):
        edition = ".".join(str(version).replace("_", ".").split(".")[:2])
        product = BY_EDITION.get((program, edition))
        if not product:
            raise ValueError("Для выбора папки обновлений укажите подтверждённую редакцию.")
    return product.folder if product else program
