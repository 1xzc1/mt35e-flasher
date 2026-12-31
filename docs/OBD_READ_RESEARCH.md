# Чтение дампа MT35E 2.1 (Meriva A, Z16XEP, K-Line) через OBD — обзор сети

Дата: 31.12.2026. Запрос: «найди в сети как считать дамп с блока через обд».
Объект: Opel Meriva A 2007, Z16XEP, Delphi/ACDelco MT35E 2.1, K-Line, адаптер CHIPSOFT J2534 Pro.

> **UPDATE 31.12.2026 (после проверки на реальном ЭБУ): чтение FLASH MT35E 2.1 по OBD РЕШЕНО без покупки загрузчиков.**
> SPS-диалект KWP2000 `23 <addr:3> <size:1>` **без ALFID** работает: после `10 85` + `27 01/02`
> запрос `23 A0 80 00 FA` возвращает `63` + 250 байт; блоки на `0xA08000`, `0xA09000`, `0xA10000`,
> `0xA7FF00` побайтно совпали со стоком SPS. Реализовано в `mt35e_flasher` (`mt35e_read_flash`,
> CLI `read-mt35e`), см. `docs/USER_GUIDE.md` §7.8 и `SESSION_STATE.md` §18. Информация ниже о
> коммерческих инструментах остаётся справочной (если нужен полный 1 МБ дамп микросхемы — только
> программатор AM29BL802CB).

---

## 1. Короткий вывод

1. **Считать FLASH через OBD на MT35E 2.1 K-Line можно**, но **не стандартными сервисами KWP2000**
   (`0x23 ReadMemoryByAddress`, `0x35 RequestUpload`), а **специализированными загрузчиками**,
   которые используют закрытую последовательность команд. Наши зонды `0x23`/`0x35` поэтому и
   получали `NRC 0x11/0x12` или молчание — это не отменяет чтение через CombiLoader/ECUF/MD Flasher.
2. **Наиболее проверенный и рекомендуемый сообществом калибровщиков путь для Meriva A K-Line —
   CombiLoader (SMS-Soft) с модулем Delphi MT35E (J2534)**: в официальной таблице применяемости
   прямо указана `Opel Meriva (2006–2009) Z16XEP (K-Line)`; чтение/запись FLASH идёт через
   диагностический разъём. Несколько отзывов: «считалось на ура», «корректно файл только комбик
   вычитывает».
3. **ECUF Flasher (Alex) genuine** тоже заявляет MT35E read/write по K-Line, но по отзывам на
   Meriva K-Line он отдаёт **1 МБ с FF/дублированием** вместо корректного 512 КБ файла, а запись
   на некоторых прошивках (Z16YNG) валит блок. Как источник дампа — с оговорками; для записи не
   использовать без проверенного стока.
4. **KESS v2 / KESS3 / клоны KESS** для Meriva A K-Line — не вариант: на форумах KESS по K-Line
   блок не читает/не идентифицирует (KESS поддерживает CAN-версии MT35E), читает «калибры» в своем
   формате; клоны KESS массово валят MT35E. **Chiploader** модуль Opel — только CAN.
5. **Полный физический дамп 1 МБ** (микросхема AM29BL802CB, 8 Мбит = 512K×16 = 1 048 576 байт,
   корпус SSOP56/TSOP56) через OBD, судя по описаниям, не отдаётся: OBD-загрузчики работают с
   областью 480–512 КБ («калибровки»/«псевдо Full»). Для настоящего full 1 МБ — только чтение
   микросхемы программатором (выпайка/панель SOP56). Это не «через OBD».

---

## 2. Форматы дампа MT35E (важно не перепутать)

По описанию магазина прошивок ECUData (https://ecudata.ru/shop/pcm/8):

| Формат | Размер | Что это |
|---|---|---|
| `Full` | 1024 КБ | полный физический дамп FLASH-микросхемы (получают программатором/некоторыми загрузчиками) |
| `Псевдо Full` | 512 КБ | область, которую читают OBD-загрузчики (CombiLoader/MD Flasher и др.) |
| `Калибровки` | 480 КБ | рабочая область калибровок/ПО; ровно наш образ SPS (`491 520` байт, `0xA08000..0xA7FFFF`) |

Там же: «ПО, считанное разными загрузчиками, может быть не совместимо по структуре чтения-записи.
Например, Kess читает и пишет в своем формате».

Практические следствия:
- наш стоковый образ из SPS — **480 КБ** (`491 520` байт, SHA-256 `ae8f800a…db0a8`, sum16 `0x133E`);
- CombiLoader, по отзывам калибровщиков, читает **корректный файл 512 КБ** (область калибровок
  внутри); MD Flasher в справке указывает для MT35E **FLASH 512 КБ (524 288 байт)**;
- ECUF/Alex на Meriva K-Line, по отзывам, читает **1 МБ**, где данные лежат с адреса `0x8000`,
  остальное `FF`, либо половины дублируются (зависит от версии) — перед использованием такой файл
  надо проверять в hex-редакторе и выделять 512 КБ;
- **нельзя писать дамп, считанный одним загрузчиком, другим** без преобразования формата и
  пересчёта КС — это одна из причин «кирпичей» MT35E.

---

## 3. Чем реально читают MT35E 2.1 K-Line через OBD

| Инструмент | Поддержка Meriva A K-Line | Что читает | Цена / что нужно | Отзывы и риски |
|---|---|---|---|---|
| **CombiLoader 2.16+ (SMS-Soft) + модуль Delphi MT35E**, комплект Opel [016] | **Да, официально**: `Opel Meriva (2006–2009) Z16XEP (K-Line)` | FLASH (чтение/запись) через диагностический разъём; J2534-адаптер | Комплект модулей 10 000 ₽ (SIMTEC70/7x, Bosch M7.6.x, M7.9.7.1, PSG16, MT35E) + базовый CombiLoader с USB-ключом/адаптером загрузчика + J2534-адаптер (CHIPSOFT J2534 Pro по данным продавца тестировался с CombiLoader; уточнять у дилера) | Лучшие отзывы по K-Line: «считалось на ура», «корректно файл только комбик вычитывает». Запись всё равно требует стабильного питания 13.8–14.2 В; есть случай обрыва записи на 3% (подняли поддержкой). Чтение безопаснее записи |
| **ECUF Flasher by Alex (genuine)** — модуль Delphi Chevrolet/Opel | Да, заявлено `GM Delco-Delphi MT35E read/write by K-Line` (и CAN) | K-Line, чтение/запись, авто-КС | Модуль 5 000 ₽ + USB-ключ 2 300 ₽; J2534-адаптер (рекомендуется OpenPort 2.0; также Scanmatik 2/2 Pro, Dialink, Mongoose; CHIPSOFT в списке не заявлен) | На Meriva K-Line читает 1 МБ с FF/дублем (нужно выделять 512 КБ); есть случаи завала при записи (Z16YNG), отломы/клоны — лотерея. Только оригинал и желательно только чтение |
| **MD Flasher, лицензия 040** `GM Delphi MT35/60/80 ECU BENCH/OBDII` | Да, заявлено OBDII/BENCH/CAN/K-Line | Read Flash / Write Flash / Checksum; MT35E — 512 КБ | Лицензия ~4 000–8 000 ₽ + USB-ключ ~2 500 ₽ + J2534-адаптер (тестировались Dialink, Scanmatik 2 Pro, Mongoose, CarDAQ-Plus 3, FTDI UART; CHIPSOFT не в списке) | Независимых отзывов именно по Meriva K-Line мало; уточнять у продавца перед покупкой |
| **KT200II / KT200 (ECUHELP)** | Заявлено в блоге продавца: Meriva 2009 1.6 16V Delco MT35 read/write via OBD | Чтение/запись/КС | Дорогой профессиональный прибор | Это маркетинговый отчёт продавца; перед покупкой проверить K-Line-вариант Meriva A |
| **KESS v2 / KESS3** (и клоны) | Каталоги обещают OBD для MT35E, но на форумах Meriva A K-Line не берёт (KESS — CAN-версии) | «Калибровки» в своём формате (1 МБ), не full | — | **Не рекомендуется** для Meriva K-Line: клоны KESS валят MT35E (Drive2, GT-Forum, Otomotiv) |
| **Chiploader 2 «Opel ECU-OBDII»** | Только CAN | FLASH read/write | — | Для Meriva A K-Line не подходит |
| **CarProg / OpelScannerPRO и пр.** | CarProg 2.1 не поддерживает (Meriva/Corsa), читает EEPROM/пин на других версиях | EEPROM/PIN, не FLASH-дамп | — | Не инструмент для дампа FLASH |

---

## 4. Если нужен полный дамп 1 МБ (не через OBD)

- Микросхема: **AM29BL802CB** (8 Мбит, 512K×16, 3 В, TSOP56/SSOP56; в блоках встречается
  `AM29BL802CB-65RZE`).
- Читается программатором: TL866II Plus / T48 / XGecu T56 + адаптер SOP56 (у XGecu есть
  `ADP-SSO-056-0.8` именно с поддержкой AM29BL802CB), Orange5 и др.
- Плюсы: полный физический дамп 1 МБ (включая область, недоступную по OBD), не зависит от
  закрытого протокола.
- Минусы: вскрытие блока (герметик), выпайка/установка SSOP56, риск повредить плату/чип; после
  чтения нужен корректный дамп для записи. Это способ для донора/восстановления, а не «быстро
  считать по OBD».

---

## 5. Что это значит для нашего проекта

- Публичного описания/открытого кода протокола чтения MT35E по K-Line найти не удалось: GitHub-
  поиск по `MT35E`, `Delphi MT35`, `MT35E flasher` пуст; в сети только коммерческие загрузчики.
- Значит, **своё чтение в `mt35e_flasher` можно добавить только по логу чтения**, аналогично тому,
  как мы сняли последовательность программирования с SPS:
  1. найти у кого есть CombiLoader + модуль MT35E (или ECUF/MD Flasher) и считать дамп Meriva;
  2. одновременно снять лог J2534/K-line (прокси-J2534 DLL или сниффер K-line);
  3. сравнить полученный 512 КБ дамп с нашим стоковым образом SPS (480 КБ, sum16 `0x133E`) —
     это проверит и корректность чтения, и смещение области;
  4. после разбора последовательности добавить `read` в `mt35e.py`/CLI/GUI (только чтение, без
     записи).
- Самый дешёвый способ получить дамп сейчас — **попросить сервис/калибровщика с CombiLoader
  прочитать блок** (только чтение, ~5–10 минут, питание 13.8–14.2 В) и отдать файл 512 КБ.
  Покупка CombiLoader только ради одного дампа экономически невыгодна (если нет других Opel).
- **Не использовать** отломы/клоны KESS и «бесплатные» Alex/ECUF: риск завалить блок, а нам потом
  поднимать его SPS/CombiLoader.

---

## 6. Источники (проверено 31.12.2026)

- CombiLoader, официальная страница модуля Opel (MT35E, Meriva 2006–2009 Z16XEP K-Line, 10 000 ₽):
  https://almisoft.ru/combiloader_SIMTEC7x.htm
- CombiLoader MT35E (J2534), описание окна/схемы на столе:
  https://chiptuner.ru/content/cl_mt35e/ и http://auto-scaner.com/ecu_help/combildr/mt35eprog.htm
- CombiLoader J2534 (любой J2534 теоретически, проверка на живом ЭБУ):
  https://almisoft.ru/J2534.htm
- CHIPSOFT J2534 Pro: «CombiLoader ... протестированы в объёме имеющихся модулей»:
  https://ecutools.ru/brands/chipsoft/
- ECUF Flasher, модуль Delphi Chevrolet/Opel (MT35E K-Line, 5 000 ₽):
  https://eobd.ru/ecuflash-chevrolet-opel-delphi
- ECUF Flasher, прайс/описание (USB-ключ 2 300 ₽, MT35E K-Line и CAN):
  https://ecuflash.ru/forum/topic/74-ecuf-flasher/
- MD Flasher, лицензия 040 (OBDII/BENCH/CAN/K-Line, Read Flash 512 КБ, 4000 ₽):
  https://mdflasher.info/license040_2.html , https://mdflasher.ru/modules/040-gm-delphi-mt356080-ecu-benchobdii
- MD Flasher USB-ключ и J2534 (Dialink/Scanmatik/...):
  https://eobd.ru/mdflasher-usb-key , https://obdmag.ru/md-flasher
- ECUData, форматы Full 1024 / Псевдо Full 512 / Калибровки 480 КБ:
  https://ecudata.ru/shop/pcm/8
- Отзывы/практика:
  - https://gt-forum.info/threads/4728/ (Meriva 2008 MT35E 2.1 K-line: CombiLoader read OK, запись прервалась на 3%)
  - https://otomotiv-forum.com/threads/chip-tyuning-opel-meriva-mkpp-alex-flasher-otlom-proshivka-yevro-2-otklyuchit-twinport-otklyuchit-egr.60558/
    (Alex K-line: 1 МБ с дублем; «корректно файл только комбик вычитывает»)
  - https://oktja.ru/topic/138865-opel-meriva-2007%D0%B3-ecu-mt35e21/ (Alex: калибровки с 0x8000, остальное FF; KESS K-line не берёт)
  - https://otomotiv-forum.com/threads/zavalil-blok-mt35e.26415/ (Alex прочитал 1 МБ, запись завалила блок; совет — CombiLoader)
  - https://drive2.ru/o/b/603034300153090757/ (восстановление MT35E после KESS)
  - https://gt-forum.info/threads/5309/ (KESS пишет калибры в свой формат, валлит MT35E)
  - https://ecutools.ru/chip-tuning/chiploader-2/ (Chiploader Opel ECU-OBDII — только CAN)
  - https://forum.adact.ru/topic/20358-chem-chitatpisat-blok-delphi-mt35e/ (старая тема: чтение микросхемы AM29BL802CB; в конце — спорное утверждение про K-Line)
  - https://www.ecuhelp.org/kt200ii-read-write-opel-meriva-1-6-16v-delco-mt35-via-obd/ (маркетинговый отчёт KT200II)
- Микросхема AM29BL802CB (8 Мбит, 512K×16, TSOP56/SSOP56), адаптер XGecu SOP56:
  https://www.alldatasheet.net/datasheet-pdf/pdf/178673/AMD/AM29BL802CB.html ,
  https://xgecu.myshopify.com/products/xgecu-sop56-adapter-no-need-to-solder-chip-support-am29bl802cb-am29bl162cb-only-on-t56-programmer
