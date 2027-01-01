# Отказ от гарантий и ограничение ответственности / Disclaimer

## Русский

**Использование только на свой страх и риск, без каких-либо гарантий.**

Программное обеспечение **MT35E Flasher**, исходный код, прошивки ЭБУ, дампы, калибровки,
кандидаты патчей, отчёты и любые сопутствующие файлы предоставляются **«КАК ЕСТЬ» (AS IS)**,
без каких-либо явных или подразумеваемых гарантий, включая гарантии работоспособности,
товарной пригодности и пригодности для конкретной цели.

Авторы и участники проекта **не несут ответственности** за любые прямые, косвенные, случайные
или последующие убытки, включая, но не ограничиваясь:
- повреждение («кирпич») ЭБУ, невозможность восстановления блока, повреждение автомобиля;
- отказ систем автомобиля, ДТП, травмы, материальный ущерб;
- потерю данных, нарушение экологических норм, несоответствие требованиям техосмотра;
- нарушение местного законодательства при использовании на дорогах общего пользования.

Запись изменённой прошивки в реальный ЭБУ — потенциально необратимая операция. Перед записью
необходимо сделать резервную копию стока, обеспечить стабильное питание и иметь проверенный
план восстановления (SPS, программатор). Реальная запись нашим инструментом (`program`) на
реальном ЭБУ не проверялась; проверена только запись стокового образа через SPS.

Приоритетным и единственным проверенным на реальном ЭБУ MT35E адаптером является **CHIPSOFT
J2534 Pro** (а также его нативный USB-режим). Подключение любых других J2534-1 адаптеров,
непротестированных DLL и сторонних устройств — **только на свой страх и риск**; автор не гарантирует
их совместимость с MT35E 2.1 и не несёт ответственности за последствия. Перед записью через
сторонний адаптер проверяйте связь только операциями чтения.

Прошивки и калибровки могут содержать материалы, права на которые принадлежат GM/Opel/Delphi
или другим правообладателям; они предоставлены исключительно для личного ознакомления,
исследования и резервного копирования. Не используйте проект в коммерческих целях и там, где
это запрещено применимым законодательством. Используя любые файлы репозитория, вы принимаете
эти условия и всю ответственность на себя.

## English

**Use at your own risk. No warranties of any kind.**

The **MT35E Flasher** software, source code, ECU firmware images, dumps, calibrations, patch
candidates, reports and any related files are provided **"AS IS"**, without warranty of any kind,
express or implied, including but not limited to merchantability, fitness for a particular
purpose and non-infringement.

The authors and contributors shall **not be liable** for any direct, indirect, incidental or
consequential damages, including ECU bricking, vehicle damage, accidents, injuries, data loss,
regulatory violations or legal consequences.

Flashing modified firmware to a real ECU is potentially irreversible. Always keep a stock backup,
use stable power and have a recovery path (SPS/programmer) ready. Real-ECU writing with this
tool's `program` command has not been tested on a real vehicle; only stock flashing via SPS has
been verified. Firmware/calibration files may contain materials owned by GM/Opel/Delphi or other
rights holders and are provided for personal study, research and backup purposes only.
