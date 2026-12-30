# LAB_LOG

Універсальна копія пайплайна без прив'язки до конкретної гри: ігрові дані, кеші, робочі теки
та профілі не переносились. Приклади й шаблони: `config.example.json`, `glossary.example.json`,
`profiles/<name>/` (створюється `init-profile`).

2026-12-30 універсальна копія: повністю замінено вісім кореневих файлів-заглушок; перевірено правки common.py, build.py, llm.py, cli.py і тестів.
compileall — exit 0; unittest discover — Ran 286 tests, OK (skipped=22); pipeline.py --help — exit 0.
init-profile __smoke — exit 0; створено чотири очікувані файли профілю, профіль і порожню теку profiles видалено.
Скан коду й документації без залишків заглушок і прив'язки до конкретної гри; git init/add/commit — OK. Статус: OK.
