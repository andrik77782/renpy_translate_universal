## uk_terms.rpy
##
## Українська локалізація динамічних англійських значень, які гра показує через
## інтерполяцію [...]: терми (child/kid/Mx/...), займенники (they/them/...),
## імена персонажів, назви речей (bike/scarf/pencil/...) і значення
## ConditionalVariable (prologue.ride, ffun.tea_type, ...).
##
## Патчиться ЛИШЕ renpy.substitutions.interpolate (шар відображення): значення
## перекладаються в момент показу тексту. Логіка гри, порівняння англійських
## значень (p.uses_term(...), opal.term in oo.names, ...) і збереження не змінюються.
##
## Формат значення: рядок (тільки називний) або список із 7 відмінків
## [nom, gen, dat, acc, ins, loc, voc]; специфікація у тексті [expr:gen]
## чи [expr:Gen] (велика літера = з великої літери) вибирає потрібний відмінок.

init 999 python:

    import renpy as _uk_renpy

    UK_WORDS = {
        "they": "вони",
        "them": "їх",
        "their": "їхній",
        "theirs": "їхнє",
        "themself": "себе",
        "they're": "вони",
        "they've": "вони",
        "they_re": "вони",
        "they_ve": "вони",
        "she": "вона",
        "her": "її",
        "hers": "її",
        "herself": "себе",
        "she's": "вона",
        "he": "він",
        "him": "його",
        "his": "його",
        "himself": "себе",
        "he's": "він",
        "he was": "він",
        "she was": "вона",
        "they were": "вони",
        "you": "ти",
        "your": "твій",
        "they/them": "вони/їх",
        "she/her": "вона/її",
        "he/him": "він/його",
        "are": "",
        "is": "",
        "were": "",
        "was": "",
        "have": "",
        "has": "",
        "do": "",
        "does": "",
        "s": "",
        "es": "",
        "haven't": "",
        "hasn't": "",
        "aren't": "",
        "isn't": "",
        "don't": "",
        "doesn't": "",
        "Qiu": "Цю",
        "Tamarack": "Тамарак",
        "Opal": "Опал",
        "Ren": "Рен",
        "Baxter": "Бакстер",
        "Darren": "Даррен",
        "Vianca": "В'янка",
        "Serenity": "Сереніті",
        "Pran": "Пран",
        "Devin": "Девін",
        "Nichole": "Ніколь",
        "Frederick": "Фредерік",
        "Everett": "Еверетт",
        "Austin": "Остін",
        "Joey": "Джої",
        "Dev": "Дев",
        "Yusuf": "Юсуф",
        "Uncle": "Дядько",
        "Mr. Yusuf": "Пан Юсуф",
        "Mr. Baumann": "Пан Бауманн",
        "Mrs. Baumann": "Пані Бауманн",
        "Mr. Lin": "Пан Лінь",
        "Mrs. Lin": "Пані Лінь",
        "Mr. Murray": "Пан Мюррей",
        "Mrs. Murray": "Пані Мюррей",
        "Mrs. Dawes": "Пані Доз",
        "Tamarack and Qiu": "Тамарак і Цю",
        "qiu": "Цю",
        "tam": "Тамарак",
        "Qiu's ": "Цю ",
        "Tamarack's ": "Тамарак ",
        "Baxter's ": "Бакстер ",
        "Darren's ": "Даррен ",
        "Clara": "Клара",
        "Granny": "Бабуся",
        "granny": "бабуся",
        "your granny": "твоя бабуся",
        "Grandma": "Бабуся",
        "Grandpa": "Дідусь",
        "grandpa": ["дідусь", "дідуся", "дідусеві", "дідуся", "дідусем", "дідусеві", "дідусю"],
        "Mx.": "Пан/Пані",
        "Ms.": "Пані",
        "Mr.": "Пан",
        "Miss": "Панна",
        "Sir": "Добродій",
        "Madam": "Пані",
        "Honorific": "Звертання",
        "honorific": "звертання",
        "Mom": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "mom": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "Mama": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "Mum": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "Ma": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "Мама": ["мама", "мами", "мамі", "маму", "мамою", "мамі", "мамо"],
        "Mommy": ["матуся", "матусі", "матусі", "матусю", "матусею", "матусі", "матусю"],
        "Матуся": ["матуся", "матусі", "матусі", "матусю", "матусею", "матусі", "матусю"],
        "Мамуся": ["матуся", "матусі", "матусі", "матусю", "матусею", "матусі", "матусю"],
        "Mother": ["мати", "матері", "матері", "матір", "матір'ю", "матері", "мамо"],
        "Мати": ["мати", "матері", "матері", "матір", "матір'ю", "матері", "мамо"],
        "Мамочка": ["мамочка", "мамочки", "мамочці", "мамочку", "мамочкою", "мамочці", "мамочко"],
        "Ненька": ["ненька", "неньки", "неньці", "неньку", "ненькою", "неньці", "ненько"],
        "child": ["дитина", "дитини", "дитині", "дитину", "дитиною", "дитині", "дитино"],
        "daughter": ["донька", "доньки", "доньці", "доньку", "донькою", "доньці", "донько"],
        "дочка": ["дочка", "дочки", "дочці", "дочку", "дочкою", "дочці", "дочко"],
        "пасербиця": ["пасербиця", "пасербиці", "пасербиці", "пасербицю", "пасербицею", "пасербиці", "пасербице"],
        "son": ["син", "сина", "синові", "сина", "сином", "синові", "сину"],
        "kid": ["малюк", "малюка", "малюку", "малюка", "малюком", "малюку", "малюку"],
        "girl": ["дівчинка", "дівчинки", "дівчинці", "дівчинку", "дівчинкою", "дівчинці", "дівчинко"],
        "boy": ["хлопчик", "хлопчика", "хлопчику", "хлопчика", "хлопчиком", "хлопчику", "хлопчику"],
        "sibling": "брат чи сестра",
        "sister": ["сестра", "сестри", "сестрі", "сестру", "сестрою", "сестрі", "сестро"],
        "brother": ["брат", "брата", "братові", "брата", "братом", "братові", "брате"],
        "parent": "батько чи мати",
        "dad": ["тато", "тата", "татові", "тата", "татом", "татові", "тату"],
        "grandparent": "бабуся чи дідусь",
        "grandma": ["бабуся", "бабусі", "бабусі", "бабусю", "бабусею", "бабусі", "бабусю"],
        "person": ["людина", "людини", "людині", "людину", "людиною", "людині", "людино"],
        "gal": ["дівчина", "дівчини", "дівчині", "дівчину", "дівчиною", "дівчині", "дівчино"],
        "guy": ["хлопець", "хлопця", "хлопцеві", "хлопця", "хлопцем", "хлопцеві", "хлопче"],
        "aleck": ["розумник", "розумника", "розумнику", "розумника", "розумником", "розумнику", "розумнику"],
        "fancy": "ошатний",
        "pretty": "гарна",
        "cool": "крутий",
        "lovely": "милий",
        "beautiful": "вродлива",
        "handsome": "вродливий",
        "servant": ["слуга", "слуги", "слузі", "слугу", "слугою", "слузі", "слуго"],
        "maid": ["покоївка", "покоївки", "покоївці", "покоївку", "покоївкою", "покоївці", "покоївко"],
        "butler": ["дворецький", "дворецького", "дворецькому", "дворецького", "дворецьким", "дворецькому", "дворецький"],
        "noble": ["вельможа", "вельможі", "вельможі", "вельможу", "вельможею", "вельможі", "вельможо"],
        "princess": ["принцеса", "принцеси", "принцесі", "принцесу", "принцесою", "принцесі", "принцесо"],
        "prince": ["принц", "принца", "принцові", "принца", "принцом", "принцові", "принце"],
        "deity": ["божество", "божества", "божеству", "божество", "божеством", "божестві", "божество"],
        "goddess": ["богиня", "богині", "богині", "богиню", "богинею", "богині", "богине"],
        "god": ["бог", "бога", "богові", "бога", "богом", "богові", "боже"],
        "milk person": "молочар",
        "milkmaid": "молочниця",
        "milkman": "молочник",
        "highborn": ["вельможа", "вельможі", "вельможі", "вельможу", "вельможею", "вельможі", "вельможо"],
        "belle": ["красуня", "красуні", "красуні", "красуню", "красунею", "красуні", "красуне"],
        "gent": ["джентльмен", "джентльмена", "джентльменові", "джентльмена", "джентльменом", "джентльменові", "джентльмене"],
        "woman": ["жінка", "жінки", "жінці", "жінку", "жінкою", "жінці", "жінко"],
        "man": ["чоловік", "чоловіка", "чоловікові", "чоловіка", "чоловіком", "чоловікові", "чоловіче"],
        "partner": ["партнер", "партнера", "партнерові", "партнера", "партнером", "партнерові", "партнере"],
        "bride": ["наречена", "нареченої", "нареченій", "наречену", "нареченою", "нареченій", "наречена"],
        "groom": ["наречений", "нареченого", "нареченому", "нареченого", "нареченим", "нареченому", "наречений"],
        "ruler": ["володар", "володаря", "володареві", "володаря", "володарем", "володареві", "володарю"],
        "queen": ["королева", "королеви", "королеві", "королеву", "королевою", "королеві", "королево"],
        "king": ["король", "короля", "королеві", "короля", "королем", "королеві", "королю"],
        "master": ["майстер", "майстра", "майстрові", "майстра", "майстром", "майстрові", "майстре"],
        "bike": ["велосипед", "велосипеда", "велосипедові", "велосипед", "велосипедом", "велосипеді", "велосипеде"],
        "skateboard": ["скейтборд", "скейтборда", "скейтбордові", "скейтборд", "скейтбордом", "скейтборді", "скейтборде"],
        "scooter": ["самокат", "самоката", "самокатові", "самокат", "самокатом", "самокаті", "самокате"],
        "roller skates": ["роликові ковзани", "роликових ковзанів", "роликовим ковзанам", "роликові ковзани", "роликовими ковзанами", "роликових ковзанах", "роликові ковзани"],
        "pencil": ["олівець", "олівця", "олівцю", "олівець", "олівцем", "олівці", "олівцю"],
        "pen": ["ручка", "ручки", "ручці", "ручку", "ручкою", "ручці", "ручко"],
        "gel pen": ["гелева ручка", "гелевої ручки", "гелевій ручці", "гелеву ручку", "гелевою ручкою", "гелевій ручці", "гелева ручко"],
        "glitter pen": ["блискуча ручка", "блискучої ручки", "блискучій ручці", "блискучу ручку", "блискучою ручкою", "блискучій ручці", "блискуча ручко"],
        "colored pencil": ["кольоровий олівець", "кольорового олівця", "кольоровому олівцю", "кольоровий олівець", "кольоровим олівцем", "кольоровому олівці", "кольоровий олівцю"],
        "crayon": ["восковий олівець", "воскового олівця", "восковому олівцю", "восковий олівець", "восковим олівцем", "восковому олівці", "восковий олівцю"],
        "marker": ["маркер", "маркера", "маркерові", "маркер", "маркером", "маркері", "маркере"],
        "eraser": ["гумка", "гумки", "гумці", "гумку", "гумкою", "гумці", "гумко"],
        "scarf": ["шарф", "шарфа", "шарфові", "шарф", "шарфом", "шарфі", "шарфе"],
        "jacket": ["куртка", "куртки", "куртці", "куртку", "курткою", "куртці", "куртко"],
        "hat": ["капелюх", "капелюха", "капелюхові", "капелюх", "капелюхом", "капелюсі", "капелюше"],
        "beanie": ["шапка", "шапки", "шапці", "шапку", "шапкою", "шапці", "шапко"],
        "earmuffs": ["навушники", "навушників", "навушникам", "навушники", "навушниками", "навушниках", "навушники"],
        "headscarf": ["хустка", "хустки", "хустці", "хустку", "хусткою", "хустці", "хустко"],
        "sleeping bonnet": "нічний ковпак",
        "umbrella": ["парасолька", "парасольки", "парасольці", "парасольку", "парасолькою", "парасольці", "парасолько"],
        "coat": "пальто",
        "raincoat": "дощовик",
        "boots": "черевики",
        "bag": ["сумка", "сумки", "сумці", "сумку", "сумкою", "сумці", "сумко"],
        "glasses": ["окуляри", "окулярів", "окулярам", "окуляри", "окулярами", "окулярах", "окуляри"],
        "shoes": ["черевики", "черевиків", "черевикам", "черевики", "черевиками", "черевиках", "черевики"],
        "sneakers": ["кросівки", "кросівок", "кросівкам", "кросівки", "кросівками", "кросівках", "кросівки"],
        "socks": ["шкарпетки", "шкарпеток", "шкарпеткам", "шкарпетки", "шкарпетками", "шкарпетках", "шкарпетки"],
        "sweater": ["светр", "светра", "светрові", "светр", "светром", "светрі", "светре"],
        "sweaters": ["светри", "светрів", "светрам", "светри", "светрами", "светрах", "светри"],
        "hoodie": "худі",
        "t-shirt": ["футболка", "футболки", "футболці", "футболку", "футболкою", "футболці", "футболко"],
        "tank top": ["майка", "майки", "майці", "майку", "майкою", "майці", "майко"],
        "leggings": ["легінси", "легінсів", "легінсам", "легінси", "легінсами", "легінсах", "легінси"],
        "pants": ["штани", "штанів", "штанам", "штани", "штанами", "штанах", "штани"],
        "shorts": ["шорти", "шортів", "шортам", "шорти", "шортами", "шортах", "шорти"],
        "skort": ["спідниця-шорти", "спідниці-шортів", "спідниці-шортам", "спідницю-шорти", "спідницею-шортами", "спідниці-шортах", "спідниця-шорти"],
        "sweatpants": ["спортивні штани", "спортивних штанів", "спортивним штанам", "спортивні штани", "спортивними штанами", "спортивних штанах", "спортивні штани"],
        "pajamas": "піжама",
        "sleeping bag": ["спальний мішок", "спального мішка", "спальному мішку", "спальний мішок", "спальним мішком", "спальному мішку", "спальний мішку"],
        "special blanket": ["особлива ковдра", "особливої ковдри", "особливій ковдрі", "особливу ковдру", "особливою ковдрою", "особливій ковдрі", "особлива ковдро"],
        "special pillow": ["особлива подушка", "особливої подушки", "особливій подушці", "особливу подушку", "особливою подушкою", "особливій подушці", "особлива подушко"],
        "comforter": ["ковдра", "ковдри", "ковдрі", "ковдру", "ковдрою", "ковдрі", "ковдро"],
        "doll": ["лялька", "ляльки", "ляльці", "ляльку", "лялькою", "ляльці", "лялько"],
        "action figure": ["фігурка героя", "фігурки героя", "фігурці героя", "фігурку героя", "фігуркою героя", "фігурці героя", "фігурко героя"],
        "stuffed animal": "плюшева іграшка",
        "black": "чорний",
        "white": "білий",
        "blue": "синій",
        "brown": "коричневий",
        "gray": "сірий",
        "green": "зелений",
        "orange": "помаранчевий",
        "pink": "рожевий",
        "purple": "фіолетовий",
        "red": "червоний",
        "yellow": "жовтий",
        "silver": "срібний",
        "gold": "золотий",
        "pinkish red": "рожевувато-червоний",
        "striped": "смугастий",
        "stripes": "смужки",
        "plaid": "картатий",
        "plain": "однотонний",
        "fruit patterned": "у фруктовий візерунок",
        "ghost patterned": "у візерунок із привидів",
        "leaf patterned": "у листяний візерунок",
        "smiley face": "усміхнена мордочка",
        "ladybug": "сонечко",
        "monster head": "голова монстра",
        "monster": "монстр",
        "own": "власний",
        "a candy": ["цукерка", "цукерки", "цукерці", "цукерку", "цукеркою", "цукерці", "цукерко"],
        "candy": ["цукерка", "цукерки", "цукерці", "цукерку", "цукеркою", "цукерці", "цукерко"],
        "candies": ["цукерки", "цукерок", "цукеркам", "цукерки", "цукерками", "цукерках", "цукерки"],
        "coffee": ["кава", "кави", "каві", "каву", "кавою", "каві", "каво"],
        "cola": ["кола", "коли", "колі", "колу", "колою", "колі", "коло"],
        "cold apple cider": "холодний яблучний сидр",
        "ginger ale": "імбирний ель",
        "hot apple cider": "гарячий яблучний сидр",
        "hot chocolate": "гарячий шоколад",
        "lemon-lime soda": "лимоно-лаймова газована вода",
        "lemonade": "лимонад",
        "milk": "молоко",
        "milkshake": "молочний коктейль",
        "orange soda": "апельсинова газована вода",
        "root beer": "рутбір",
        "root beer float": "рутбір із морозивом",
        "Shirley Temple": "Ширлі Темпл",
        "tea": ["чай", "чаю", "чаю", "чай", "чаєм", "чаї", "чаю"],
        "water": ["вода", "води", "воді", "воду", "водою", "воді", "водо"],
        "chamomile": "ромашковий",
        "peppermint": "м'ятний",
        "mixed berry": "ягідний мікс",
        "cinnamon apple": "яблучний з корицею",
        "cow's milk": "коров'яче молоко",
        "accordion": ["акордеон", "акордеона", "акордеонові", "акордеон", "акордеоном", "акордеоні", "акордеоне"],
        "bass": ["бас", "баса", "басові", "бас", "басом", "басі", "басе"],
        "cello": ["віолончель", "віолончелі", "віолончелі", "віолончель", "віолончеллю", "віолончелі", "віолончелю"],
        "clarinet": ["кларнет", "кларнета", "кларнетові", "кларнет", "кларнетом", "кларнеті", "кларнете"],
        "drums": ["барабани", "барабанів", "барабанам", "барабани", "барабанами", "барабанах", "барабани"],
        "electric guitar": ["електрогітара", "електрогітари", "електрогітарі", "електрогітару", "електрогітарою", "електрогітарі", "електрогітаро"],
        "flute": ["флейта", "флейти", "флейті", "флейту", "флейтою", "флейті", "флейто"],
        "guitar": ["гітара", "гітари", "гітарі", "гітару", "гітарою", "гітарі", "гітаро"],
        "harmonica": ["губна гармошка", "губної гармошки", "губній гармошці", "губну гармошку", "губною гармошкою", "губній гармошці", "губна гармошко"],
        "harp": ["арфа", "арфи", "арфі", "арфу", "арфою", "арфі", "арфо"],
        "mellophone": ["мелофон", "мелофона", "мелофонові", "мелофон", "мелофоном", "мелофоні", "мелофоне"],
        "piano": ["піаніно", "піаніно", "піаніно", "піаніно", "піаніно", "піаніно", "піаніно"],
        "saxophone": ["саксофон", "саксофона", "саксофонові", "саксофон", "саксофоном", "саксофоні", "саксофоне"],
        "sousaphone": ["сузафон", "сузафона", "сузафонові", "сузафон", "сузафоном", "сузафоні", "сузафоне"],
        "trombone": ["тромбон", "тромбона", "тромбонові", "тромбон", "тромбоном", "тромбоні", "тромбоне"],
        "trumpet": ["труба", "труби", "трубі", "трубу", "трубою", "трубі", "трубо"],
        "tuba": ["туба", "туби", "тубі", "тубу", "тубою", "тубі", "тубо"],
        "ukulele": ["укулеле", "укулеле", "укулеле", "укулеле", "укулеле", "укулеле", "укулеле"],
        "violin": ["скрипка", "скрипки", "скрипці", "скрипку", "скрипкою", "скрипці", "скрипко"],
        "the mouse king": "мишачий король",
        "the great mouse king": "великий мишачий король",
        "danger": "небезпека",
        "enemy": "ворог",
        "ghost": "привид",
        "nutcracker prince": "принц-лускунчик",
        "defeating me": "перемога наді мною",
        "kidnapping Clara": "викрадення Клари",
        "What happened to wanting to be saved": "А як же бажання, щоб тебе врятували",
        "Where is Clara supposed to get a sword right now": "Звідки Кларі зараз узяти меч",
        "fairy": "фея",
        "adult": "доросла людина",
        "rich": "багатій",
        "rock": ["камінь", "каменя", "каменю", "камінь", "каменем", "камені", "каменю"],
        "paper": ["папір", "паперу", "паперу", "папір", "папером", "папері", "паперу"],
        "scissors": ["ножиці", "ножиць", "ножицям", "ножиці", "ножицями", "ножицях", "ножиці"],
        "claps": "плескіт",
        "whistles": "свист",
        "crouching": "присідає",
        "sitting": "сидить",
        "standing": "стоїть",
        "shy": "сором'язливий",
        "surly": "буркотливий",
        "chill": "невимушений",
        "nervous": "нервовий",
        "mellow": "спокійний",
        "mysterious": "загадковий",
        "didn't like": "не сподобався",
        "weren't sure about": "не були певні",
        "friend": ["друг", "друга", "другові", "друга", "другом", "другові", "друже"],
        "neighbor": ["сусід", "сусіда", "сусідові", "сусіда", "сусідом", "сусідові", "сусіде"],
        "husband": ["чоловік", "чоловіка", "чоловікові", "чоловіка", "чоловіком", "чоловікові", "чоловіче"],
        "wife": ["дружина", "дружини", "дружині", "дружину", "дружиною", "дружині", "дружино"],
        "spouse": "пара",
        "table": ["стіл", "стола", "столові", "стіл", "столом", "столі", "столе"],
        "step": ["сходинка", "сходинки", "сходинці", "сходинку", "сходинкою", "сходинці", "сходинко"],
        "random": "випадковий",
        "wonderful": "чудовий",
        "one": "одна",
        "ones": "одні",
        "wheels": "колеса",
        "Prioritized First": "Пріоритетні",
        "line": "рядок",
        "scene": "сцена",
        "custom": "власні",
        "neutral": "нейтральні",
        "feminine": "жіночі",
        "masculine": "чоловічі",
        "english": "англійська",
        "science": "наука",
        "foreign language": "іноземна мова",
        "sorcerer-robber": "чарівник-грабіжник",
        "robber": "грабіжник",
        "you'd found a friend": "ти знайшов друга",
        "you'd wanted to stay with your friends, and you had": "тобі хотілося залишитися з друзями, і ти залишився",
        "have some fun": "трохи розважитися",
        "see what she was planning": "подивитися, що вона задумала",
        "watch her be wrong": "подивитися, як вона помилиться",
        "kind of": "ніби",
        "sometimes": "іноді",
        "clouds": ["хмари", "хмар", "хмарам", "хмари", "хмарами", "хмарах", "хмари"],
        "ears": ["вуха", "вух", "вухам", "вуха", "вухами", "вухах", "вуха"],
        "houses": ["будинки", "будинків", "будинкам", "будинки", "будинками", "будинках", "будинки"],
        "mountains": ["гори", "гір", "горам", "гори", "горами", "горах", "гори"],
        "phonelines": ["лінії електропередач", "ліній електропередач", "лініям електропередач", "лінії електропередач", "лініями електропередач", "лініях електропередач", "лінії електропередач"],
        "road": ["дорога", "дороги", "дорозі", "дорогу", "дорогою", "дорозі", "дорого"],
        "trees": ["дерева", "дерев", "деревам", "дерева", "деревами", "деревах", "дерева"],
        "shoulders": ["плечі", "плечей", "плечам", "плечі", "плечима", "плечах", "плечі"],
        "smiles": ["усмішки", "усмішок", "усмішкам", "усмішки", "усмішками", "усмішках", "усмішки"],
        "spikes": ["шипи", "шипів", "шипам", "шипи", "шипами", "шипах", "шипи"],
        "squares": ["квадрати", "квадратів", "квадратам", "квадрати", "квадратами", "квадратах", "квадрати"],
        "stickers": ["наліпки", "наліпок", "наліпкам", "наліпки", "наліпками", "наліпках", "наліпки"],
        "sticks": ["палиці", "палиць", "палицям", "палиці", "палицями", "палицях", "палиці"],
        "stones": ["камінці", "камінців", "камінцям", "камінці", "камінцями", "камінцях", "камінці"],
        "stupid people": "дурні люди",
        "a scarf": ["шарф", "шарфа", "шарфові", "шарф", "шарфом", "шарфі", "шарфе"],
        "a scooter": ["самокат", "самоката", "самокатові", "самокат", "самокатом", "самокаті", "самокате"],
        "the sky": "небо",
        "the sun": "сонце",
    }

    UK_EXPRS = {
        "they": {
            "they": ["вони", "їх", "їм", "їх", "ними", "їх", "вони"],
            "she": ["вона", "її", "їй", "її", "нею", "їй", "вона"],
            "he": ["він", "його", "йому", "його", "ним", "ньому", "він"],
        },
        "them": {
            "them": ["їх", "їх", "їм", "їх", "ними", "їх", "їх"],
            "her": ["її", "її", "їй", "її", "нею", "їй", "її"],
            "him": ["його", "його", "йому", "його", "ним", "ньому", "його"],
        },
        "prologue.birthmark_those": {"that": "це", "those": "них"},
        "prologue.birthmark_them": {"it": "її", "them": "їх"},
        "prologue.birthmark_ones": {"one": "одну", "ones": "одні"},
        "prologue.birthmark_marks": {"mark": "цятку", "marks": "цятки"},
        "prologue.match_opal": {"eyes were": "очі", "hair and eyes were": "волосся та очі", "hair was": "волосся"},
        "prologue.is_girl": {"girl": "дівчина", "sometimes": "іноді дівчина", "kind of": "ніби дівчина", "": "", "False": ""},
        "prologue.candy_it_any": {"it": "її", "any": "ще одну"},
        "prologue.candy_it_them": {"it": "її", "them": "їх"},
        "prologue.candy_word": {"it": "її", "them": "їх"},
        "prologue.candy_candies": {"a candy": "цукерку", "candies": "цукерки"},
        "prologue.candy_candies2": {"candy": "цукерку", "candies": "цукерки"},
        "prologue.gold_item3": {"": "", "a ": ""},
        "prologue.not_writing_hand": {"left": "ліву", "right": "праву"},
        "p.writing_hand": {"left": {"nom": "ліва", "gen": "лівої", "dat": "лівій", "acc": "ліву", "ins": "лівою", "loc": "лівій", "voc": "ліва"}, "right": {"nom": "права", "gen": "правої", "dat": "правій", "acc": "праву", "ins": "правою", "loc": "правій", "voc": "права"}},
        "prologue.spouse": {"husband": "чоловіка", "wife": "дружину", "spouse": "пару"},
        "prologue.term": {"boy": "хлопчик", "girl": "дівчинка"},
        "prologue.qiu_relationship_term": {"friend": "друг", "neighbor": "сусід"},
        "prologue.tam_relationship_word": {"friend": "друга"},
        "prologue.collection_descriptor": {"random": "випадковими", "wonderful": "чудовими"},
        "prologue.collection_location": {"table": "стіл"},
        "prologue.eye_match_color": {"red": "рудий"},
        "prologue.hair_match_color": {"red": "рудий"},
        "pronoun_switch_freq": {"line": "рядку", "scene": "сцени"},
        "s1end.ispy_answer": {"Qiu": "Цю", "Tamarack": "Тамарак", "bag": "сумку", "clouds": "хмари", "ears": "вуха", "friend": "друга", "glasses": "окуляри", "houses": "будинки", "jacket": "куртку", "mountains": "гори", "phonelines": "лінії електропередач", "road": "дорогу", "trees": "дерева"},
        "s1end.ispy_article": {"": "", "a ": "", "my ": ""},
        "s1end.ispy_article2": {"": "", "Qiu's ": "", "Tamarack's ": "", "the ": "", "their ": "", "your ": ""},
        "s1end.match_color": {"black": "чорному", "blue": "синьому", "brown": "коричневому", "gray": "сірому", "pink": "рожевому", "purple": "фіолетовому", "white": "білому"},
        "s1end.tam_leaf_color": {"brown": "коричневий", "gold": "золотий", "orange": "помаранчевий", "pinkish red": "рожевувато-червоний", "red": "червоний", "yellow": "жовтий"},
        "sort_criteria": {"Prioritized First": "Пріоритетні"},
        "step2.instrument": {"accordion": UK_WORDS["accordion"], "bass": UK_WORDS["bass"], "cello": UK_WORDS["cello"], "clarinet": UK_WORDS["clarinet"], "drums": UK_WORDS["drums"], "electric guitar": UK_WORDS["electric guitar"], "flute": UK_WORDS["flute"], "guitar": UK_WORDS["guitar"], "harmonica": UK_WORDS["harmonica"], "harp": UK_WORDS["harp"], "mellophone": UK_WORDS["mellophone"], "piano": UK_WORDS["piano"], "saxophone": UK_WORDS["saxophone"], "sousaphone": UK_WORDS["sousaphone"], "trombone": UK_WORDS["trombone"], "trumpet": UK_WORDS["trumpet"], "tuba": UK_WORDS["tuba"], "ukulele": UK_WORDS["ukulele"], "violin": UK_WORDS["violin"]},
        "step2.old_them": {"her": "її", "him": "його", "them": "їх"},
        "step2.old_they": {"he": "він", "she": "вона", "they": "вони"},
        "step2.old_they_re": {"he's": "він", "she's": "вона", "they're": "вони", "they_re": "вони"},
        "step2.ride": {"?": "?", "bike": UK_WORDS["bike"], "roller skates": UK_WORDS["roller skates"], "scooter": UK_WORDS["scooter"], "skateboard": UK_WORDS["skateboard"]},
        "step2_phone_color": {"black": "чорний", "blue": "синій", "gold": "золотий", "green": "зелений", "pink": "рожевий", "purple": "фіолетовий", "red": "червоний", "silver": "срібний", "white": "білий"},
        "temp_both_descriptor": {"nervous": "нервовими", "mellow": "спокійними", "surly": "буркотливими", "False": ""},
        "temp_has": {"has": "", "have": ""},
        "temp_plural": {"": "", "s": ""},
        "temp_qiu_descriptor": {"": "", "shy": "сором'язлива", "surly": "буркотлива", "chill": "невимушена"},
        "temp_tam_descriptor": {"": "", "shy": "сором'язлива", "surly": "буркотлива", "chill": "невимушена"},
        "temp_them": {"her": "її", "him": "його", "them": "їх"},
        "temp_they": {"he": "він", "she": "вона", "they": "вони"},
        "temp_they_were": {"he was": "він був", "she was": "вона була", "they were": "вони були"},
        "terms": {"custom": "власними", "feminine": "жіночими", "masculine": "чоловічими", "neutral": "нейтральними"},
        "walks.rps_round3": {"paper": "папір", "rock": "камінь", "scissors": "ножиці"},
        "walks.darren_round3": {"paper": "папір", "rock": "камінь", "scissors": "ножиці"},
        "walks.snack_title": {"king": UK_WORDS["king"], "master": UK_WORDS["master"]},
        "walks_wheels.baxter_adjective": {"cool": "крутий", "didn't like": "несподобався", "mysterious": "загадковий", "weren't sure about": "непевний"},
        "walks_wheels.darren_adjective": {"cool": "крутий", "didn't like": "несподобався", "weren't sure about": "непевний"},
        "wheels": {"wheels": "колеса"},
        "wheels.bandage_used": {"fruit patterned": "фруктовий", "ghost patterned": "з привидами", "ladybug": "із сонечками", "leaf patterned": "з листям", "monster head": "із головою монстра", "own": "власний", "plaid": "картатий", "plain": "однотонний", "smiley face": "із усмішкою", "striped": "смугастий"},
        "wheels.bax_ride": {"scooter": "самокат", "skateboard": "скейтборд", "bike": "велосипед"},
        "wheels.mc_swap_ride": {"bike": UK_WORDS["bike"], "scooter": UK_WORDS["scooter"], "skateboard": UK_WORDS["skateboard"], "roller skates": UK_WORDS["roller skates"]},
        "wheels.tam_ride": {"bike": UK_WORDS["bike"], "scooter": UK_WORDS["scooter"], "skateboard": UK_WORDS["skateboard"], "roller skates": UK_WORDS["roller skates"]},
        "ffun.antagonize_nutcracker": {"defeating me": "перемогою наді мною", "kidnapping Clara": "викраденням Клари", "the great mouse king": "великим мишачим королем"},
        "ffun.assumed_role": {"Clara": "Кларою", "the mouse king": "мишачим королем"},
        "ffun.other_role": {"Clara": "Кларою", "the mouse king": "мишачим королем"},
        "ffun.enemy_name": {"danger": "ворог", "enemy": "ворог", "ghost": "привид", "monster": "монстр", "nutcracker prince": "принц-лускунчик"},
        "ffun.party_comparison": {"adult": "дорослий", "fairy": "казковий", "princess": "принцесин", "rich": "багатий"},
        "ffun.tam_tea": {"chamomile": "ромашковий"},
        "ffun.tea_type": {"any": "будь-який", "chamomile": "ромашковий", "cinnamon apple": "яблучний з корицею", "milk": "молоко", "mixed berry": "ягідний мікс", "peppermint": "м'ятний", "water": "вода"},
        "ffun.want_help": {"What happened to wanting to be saved": "А як же бажання, щоб тебе врятували", "Where is Clara supposed to get a sword right now": "Звідки Кларі зараз узяти меч"},
        "ffun.who_chinese": {" and ": " і ", "your": "твоєї"},
        "hseek.make_noise": {"claps": "плескіт", "whistles": "свист"},
        "hseek.qiu_position": {"crouching": "присідає", "sitting": "сидить", "standing": "стоїть"},
        "magic.grantable2": {"you'd found a friend": "ти знайшов друга", "you'd wanted to stay with your friends, and you had": "тобі хотілося залишитися з друзями, і ти залишився"},
        "magic.motivation": {"have some fun": "трохи розважитися", "see what she was planning": "подивитися, що вона задумала", "watch her be wrong": "подивитися, як вона помилиться"},
        "pj.bedding": {"comforter": "ковдру", "sleeping bag": "спальний мішок"},
        "pj.gym_bottom": {"leggings": "легінси", "pants": "штани", "shorts": "шорти", "skort": "спідницю-шорти", "sweatpants": "спортивні штани"},
        "pj.gym_top": {"hoodie": "худі", "sweater": "светр", "t-shirt": "футболку", "tank top": "майку"},
        "pj.tam_color": {"blue": "синій", "green": "зелений", "orange": "помаранчевий", "purple": "фіолетовий", "qiu": "Цю", "red": "червоний"},
        "pj.tam_subject": {"science": "науку", "english": "англійську", "foreign language": "іноземну мову"},
        "assist.spoke_to_qiu": {"me": "мене", "that": "того"},
        "prologue.writing_instrument": {"crayon": UK_WORDS["crayon"], "gel pen": UK_WORDS["gel pen"], "glitter pen": UK_WORDS["glitter pen"], "marker": UK_WORDS["marker"], "pen": UK_WORDS["pen"], "pencil": UK_WORDS["pencil"]},
        "prologue.writing_compliment_item": {"colored pencil": "кольоровий олівець", "eraser": "гумка"},
        "prologue.comfort_item": {"action figure": "фігурка героя", "doll": "лялька", "special blanket": "особлива ковдра", "special pillow": "особлива подушка", "stuffed animal": "плюшева іграшка"},
        "prologue.diner_drink": {"Shirley Temple": "Ширлі Темпл", "coffee": "каву", "cola": "колу", "cold apple cider": "холодний яблучний сидр", "ginger ale": "імбирний ель", "hot apple cider": "гарячий яблучний сидр", "hot chocolate": "гарячий шоколад", "lemon-lime soda": "лимоно-лаймову газовану воду", "lemonade": "лимонад", "milk": "молоко", "milkshake": "молочний коктейль", "orange soda": "апельсинову газовану воду", "root beer": "рутбір", "root beer float": "рутбір із морозивом", "tea": "чай", "water": "воду"},
        "prologue.gold_item": {"clothes": "одяг", "eye": "око", "eyes": "очі", "hair": "волосся"},
        "prologue.gold_item2": {"clothes": "одяг", "eye color": "колір очей", "eyes": "очі", "hair": "волосся"},
        "prologue.kid_terms": {", ": ", "},
        "prologue.ride": {"bike": UK_WORDS["bike"], "roller skates": UK_WORDS["roller skates"], "scooter": UK_WORDS["scooter"], "skateboard": UK_WORDS["skateboard"]},
        "prologue.sorcerer_robber": {"robber": "грабіжник", "sorcerer-robber": "чарівник-грабіжник"},
        "prologue.not_darren_item": {"glasses": "окуляри"},
    }

    UK_STEMS = (
        ("Mr. ", "Пан "),
        ("Mrs. ", "Пані "),
        ("Ms. ", "Пані "),
        ("Mx. ", "Пан/Пані "),
        ("Mr. ", "Пан "),
    )

    UK_JOINERS = (
        (", and ", ", і "),
        (" and ", " і "),
        (" or ", " чи "),
        (", ", ", "),
        ("/", "/"),
    )

    UK_CASES = ("nom", "gen", "dat", "acc", "ins", "loc", "voc")


    # Контекстні формат-специфікації для службових PronounVerb.
    # Звичайні [s]/[es]/[do] і далі працюють як раніше; нові форми
    # використовуються лише там, де переклад явно просить [s:like], [es:do] тощо.
    UK_SERVICE_VERBS = {
        "do": {
            "like": {"do": "не люблять", "does": "не любить"},
            "not": {"do": "не мають", "does": "не має"},
        },
        "have": {
            "have": {"have": "мають", "has": "має"},
        },
        "s": {
            "like": {"": "люблять", "s": "любить"},
            "need": {"": "потребують", "s": "потребує"},
            "work": {"": "працюють", "s": "працює"},
            "friend": {"": "друзів", "s": "друга"},
        },
        "es": {
            "do": {"": "роблять", "es": "робить"},
        },
        "themself": {
            "told": {
                "themself": "самі мені про це сказали",
                "herself": "сама мені про це сказала",
                "himself": "сам мені про це сказав",
            },
        },
    }


    UK_POSSESSIVES = {
        "my": {
            "m": {"nom": "мій", "gen": "мого", "dat": "моєму", "acc": "мого",
                  "ins": "моїм", "loc": "моєму", "voc": "мій"},
            "f": {"nom": "моя", "gen": "моєї", "dat": "моїй", "acc": "мою",
                  "ins": "моєю", "loc": "моїй", "voc": "моя"},
            "n": {"nom": "моє", "gen": "мого", "dat": "моєму", "acc": "моє",
                  "ins": "моїм", "loc": "моєму", "voc": "моє"},
        },
        "your": {
            "m": {"nom": "твій", "gen": "твого", "dat": "твоєму", "acc": "твого",
                  "ins": "твоїм", "loc": "твоєму", "voc": "твій"},
            "f": {"nom": "твоя", "gen": "твоєї", "dat": "твоїй", "acc": "твою",
                  "ins": "твоєю", "loc": "твоїй", "voc": "твоя"},
            "n": {"nom": "твоє", "gen": "твого", "dat": "твоєму", "acc": "твоє",
                  "ins": "твоїм", "loc": "твоєму", "voc": "твоє"},
        },
    }


    # Singular feminine nouns whose nominative does not end in -а/-я.
    UK_FEMININE_NOM = {"мати"}


    class UkWord(str):
        """str-підклад із формами відмінків: format(word, "gen") -> родовий."""

        def __new__(cls, forms):
            if isinstance(forms, dict):
                nom = forms.get("nom", "")
            elif isinstance(forms, (list, tuple)):
                nom = forms[0] if forms else ""
                forms = dict(zip(UK_CASES, list(forms) + [nom] * 7))
            else:
                nom = str(forms)
                forms = {"nom": nom}
            obj = str.__new__(cls, nom)
            obj.forms = forms
            return obj

        def uk_gender(self):
            """Рід іменника за називним: -а/-я -> ж, -о/-е -> с, інакше ч."""
            low = (self.forms.get("nom") or str.__str__(self)).lower()
            if low in UK_FEMININE_NOM or low.endswith(("а", "я")):
                return "f"
            if low.endswith(("о", "е")):
                return "n"
            return "m"

        def __format__(self, spec):
            """nom/gen/dat/acc/ins/loc/voc, а також my[.case] і your[.case]."""
            if not spec:
                return str.__str__(self)
            cap = spec[:1].isupper()
            name = spec.lower()
            head, _, rest = name.partition(".")
            poss = ""
            case = name
            if head in UK_POSSESSIVES:
                case = rest or "nom"
                table = UK_POSSESSIVES[head][self.uk_gender()]
                poss = table.get(case) or table.get("nom") or ""
            out = self.forms.get(case) or self.forms.get("nom") or str.__str__(self)
            if poss:
                out = poss + " " + out
            if cap:
                out = out[:1].upper() + out[1:]
            return out

        def lower(self):
            return self

        def upper(self):
            return self

        def title(self):
            return self

        def capitalize(self):
            s = str.__str__(self)
            return s[:1].upper() + s[1:]


    _UK_ASSET_SUFFIXES = (
        ".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tga",
        ".ogg", ".mp3", ".wav", ".opus", ".mp4", ".webm", ".ttf", ".otf",
    )


    def _uk_is_asset_path(s):
        """Чи цей рядок є шляхом до ресурсу, а не текстом для гравця."""
        lower = s.lower()
        return any(lower.endswith(suffix) for suffix in _UK_ASSET_SUFFIXES)


    def _uk_is_strlike(value):
        if isinstance(value, str):
            return True
        cls = type(value)
        if cls.__name__ in ("Term", "Pronoun", "PronounVerb", "CustomPronoun",
                            "ConditionalVariable", "Variable"):
            return cls.__str__ is not object.__str__
        return False


    def uk_word(value, expr=None, fmt=None):
        """Перекладає одне значення, що потрапило в [...] (лише для показу)."""
        if isinstance(value, UkWord):
            return value
        if value is None or value is False:
            return ""
        if not isinstance(value, str):
            if not _uk_is_strlike(value):
                return value
            try:
                value = str(value)
            except Exception:
                return value
        if expr and fmt:
            service = UK_SERVICE_VERBS.get(expr, {}).get(fmt)
            if service:
                try:
                    hit = service.get(value)
                except TypeError:
                    hit = None
                if hit is not None:
                    return UkWord(hit)
        if expr:
            tbl = UK_EXPRS.get(expr)
            if tbl:
                try:
                    hit = tbl.get(value)
                except TypeError:
                    hit = None
                if hit is not None:
                    return UkWord(hit)
        forms = UK_WORDS.get(value)
        if forms is not None:
            return UkWord(forms)
        for stem, ukstem in UK_STEMS:
            if value.startswith(stem):
                return UkWord(ukstem + value[len(stem):])
        for joiner, ukjoiner in UK_JOINERS:
            if joiner in value:
                parts = value.split(joiner)
                mapped = [UK_WORDS.get(p.strip()) for p in parts]
                if all(m is not None for m in mapped):
                    return UkWord(ukjoiner.join(str(UkWord(m)) for m in mapped))
        # A format spec needs fallback forms even for unlisted/custom values.
        return UkWord(value) if fmt else value


    import renpy.substitutions as _uk_subst

    _uk_original_interpolate = _uk_subst.interpolate


    def _uk_language_enabled():
        prefs = getattr(getattr(_uk_renpy, "game", None), "preferences", None)
        if prefs is None:
            try:
                prefs = _preferences
            except NameError:
                prefs = None
        if prefs is not None:
            lang = getattr(prefs, "language", None)
        else:
            lang = getattr(_uk_renpy.config, "language", None)
        return lang == "ukrainian"

    def _uk_interpolate(s, scope):
        """Копія renpy.substitutions.interpolate + uk_word(value, code)."""
        if not _uk_language_enabled():
            return _uk_original_interpolate(s, scope)
        rv = ""

        for lit, expr, conv, fmt in _uk_subst.parse(s):
            if lit:
                rv += lit

            if expr is None:
                continue

            if conv is None:
                conv = ""
            elif not conv:
                raise ValueError("conversion specifier cannot be empty")

            code = expr.strip()

            if not code:
                raise ValueError("expected expression")

            if code[-1] == "=":
                rv += expr
                code = code[:-1]

                if not conv and fmt is None:
                    conv = "r"

            if _uk_renpy.config.interpolate_exprs:
                if (code in scope) and _uk_subst.SIMPLE_NAME.match(code):
                    value = scope[code]
                else:
                    try:
                        value = _uk_renpy.python.py_eval(code, {}, scope)
                    except Exception as e:
                        if _uk_renpy.config.interpolate_exprs == "fallback":
                            try:
                                value, _ = _uk_subst.formatter.get_field(code, (), scope)
                            except Exception:
                                raise e
                        else:
                            raise e
            else:
                value, _ = _uk_subst.formatter.get_field(code, (), scope)

            # DynamicImage та інші ресурси використовують англійські імена файлів.
            # Наприклад, [p.doll.eye.color].webp має стати red.webp,
            # а не червоний.webp; перекладати можна лише видимий текст.
            if "r" not in conv and not _uk_is_asset_path(s):
                value = uk_word(value, code, fmt)

            if conv:
                value = _uk_subst.convert(value, conv, scope)

            if fmt is None:
                fmt = ""

            rv += format(value, fmt)

        return rv

    _uk_subst.interpolate = _uk_interpolate
