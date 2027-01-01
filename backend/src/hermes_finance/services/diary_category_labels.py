"""A reviewed category vocabulary shared by local previews and both review files."""

from collections import Counter

from hermes_finance.spending_files import digest, normalize

GROUPS = (
    "Продукты",
    "Кафе и рестораны",
    "Питание",
    "Связь",
    "Техника",
    "Жильё",
    "Ипотека",
    "ЖКХ",
    "Дом",
    "Транспорт",
    "Здоровье",
    "Образование",
    "Подписки",
    "Путешествия",
    "Спорт",
    "Одежда",
    "Книги",
    "Хобби",
    "Красота",
    "Досуг",
    "Подарки",
    "Прочее",
)
SAFE = set(GROUPS) | {
    "Рестораны",
    "Кафе",
    "Аптеки",
    "Супермаркеты",
    "Электроника",
    "Одежда и обувь",
    "Покупки",
    "Развлечения",
    "Товары для дома",
    "Быт",
    "Коммунальные услуги",
    "Такси",
    "Интернет",
    "Мобильная связь",
    "Медицина",
    "Услуги",
    "Авто",
    "АЗС",
    "Финансы",
    "Платежи",
    "Другие расходы",
    "Другое",
    "Без категории",
    "Без группы",
    "Дом и ремонт",
    "Фастфуд",
    "Помощь близким",
    "Дни рождения",
    "Аренда жилья",
    "Страхование",
    "Стоматология",
    "Благотворительность",
    "Доставка еды",
    "Налоги",
    "Питомцы",
    "Общественный транспорт",
    "Кредит",
    "Ремонт",
    "Маркетплейсы",
    "Цветы",
    "Цифровые товары",
    "Аксессуары",
}
# Only an exact, normalized category match. Never derive labels from a
# merchant, a purpose, the text of a note or an arbitrary substring.
_DEFAULTS = {normalize(name): name for name in SAFE} | {
    "МАМЕ": "Помощь близким",
    "ТЕННИС": "Спорт",
    "ФУТБОЛ": "Спорт",
    "ЖИЛЬЕ": "Жильё",
    "ИПОТЕЧНЫЙ ПЛАТЕЖ": "Ипотека",
    "ИПОТЕЧНЫЙ ПЛАТЁЖ": "Ипотека",
    "ФАСТ-ФУД": "Фастфуд",
    "МЕДИЦИНСКИЕ УСЛУГИ": "Здоровье",
    "СПОРТИВНЫЕ ТОВАРЫ": "Спорт",
    "СВЯЗЬ, ИНТЕРНЕТ И ТВ": "Связь",
    "КУЛЬТУРА И ИСКУССТВО": "Досуг",
    "АКТИВНЫЙ ОТДЫХ": "Досуг",
    "ПРОЧИЕ РАСХОДЫ": "Прочее",
    "КРЕДИТЫ": "Кредит",
    "НОУТБУК": "Техника",
    "СМАРТФОН": "Техника",
}


def category_key(name):
    return digest(normalize(name))


class ExportLabels:
    """Number aliases per read. Equal names never merge two categories."""

    def __init__(self, names, choices):
        self.choices = choices
        self.names = {}
        self.labels = {}
        self.refs = {}
        self.counts = Counter()
        self.hidden = 0
        for name in names:
            self.category(name)

    def category(self, name):
        key = category_key(name)
        if key not in self.labels:
            self.names[key] = name
            base = self.choices.get(key)
            if base not in SAFE:
                base = _DEFAULTS.get(normalize(name))
            if base:
                self.counts[base] += 1
                n = self.counts[base]
                label = base if n == 1 else f"{base} ({n})"
            else:
                self.hidden += 1
                label = f"Категория {self.hidden}"
            self.labels[key] = label
            self.refs[key] = f"c{len(self.refs) + 1}"
        return self.labels[key]

    def category_ref(self, name):
        self.category(name)
        return self.refs[category_key(name)]

    def editor(self):
        return [
            dict(
                ref=f"c{n}",
                category=name,
                label=self.labels[key],
                choice=self.choices.get(key),
            )
            for n, (key, name) in enumerate(self.names.items(), 1)
        ]

    def change(self, ref, label):
        index = int(ref[1:]) - 1
        if not 0 <= index < len(self.names):
            raise ValueError("Категория больше не входит в разбор.")
        if label is not None and label not in SAFE:
            raise ValueError("Выбери название из списка безопасных категорий.")
        key = list(self.names)[index]
        choices = {**self.choices, key: label}
        preview = ExportLabels(self.names.values(), choices)
        return key, preview.editor()
