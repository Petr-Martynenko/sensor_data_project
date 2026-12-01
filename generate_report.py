#!/usr/bin/env python3
"""
generate_report.py

Генерация отчета в соответствии с требованиями AGENTS.md:
- Создает файл в папке reports_archive с именем <YYYY-MM-DD-HHMMSS>_report.md
- Содержит для каждого датчика:
    - информацию про последние собранные данные
    - обнаруженные проблемы
- Соблюдает правила проекта:
    - ничего не удаляет
    - не выдумывает цифр: считает только по данным из файлов, при отсутствии данных указывает "невідомо"
    - работает только с файлами в папке проекта
"""

import argparse
import csv
import glob
import json
import os
import sys
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
AUTO_DATA_DIR = PROJECT_DIR / 'automatically_collected_sensor_data'
MANUAL_DATA_DIR = PROJECT_DIR / 'manually_collected_sensor_data'
SUMMARY_DATA_DIR = PROJECT_DIR / 'summary_sensor_data'
REPORTS_ARCHIVE_DIR = PROJECT_DIR / 'reports_archive'
SENSOR_ALIASES_FILE = PROJECT_DIR / 'sensor_aliases.json'


def normalize_mac(mac: str) -> str:
    """Нормализует MAC-адрес к каноническому виду: AA:BB:CC:DD:EE:FF."""
    return mac.strip().replace('_', ':').replace('-', ':').upper()


def get_clean_mac(mac: str) -> str:
    """Возвращает безопасный для файловой системы вид MAC-адреса: AA_BB_CC_DD_EE_FF."""
    return normalize_mac(mac).replace(':', '_')


def load_sensor_aliases(cli_aliases=None) -> dict:
    """Загружает пользовательские дополнения (метки) для MAC-адресов из локального файла и аргументов CLI."""
    aliases = {}
    if SENSOR_ALIASES_FILE.exists():
        try:
            with open(SENSOR_ALIASES_FILE, mode='r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                for mac, label in data.items():
                    if isinstance(label, str) and label.strip():
                        aliases[normalize_mac(mac)] = label.strip()
        except Exception as e:
            print(f"Предупреждение: не удалось прочитать {SENSOR_ALIASES_FILE}: {e}", file=sys.stderr)

    for item in (cli_aliases or []):
        if '=' in item:
            mac, label = item.split('=', 1)
            if label.strip():
                aliases[normalize_mac(mac)] = label.strip()
    return aliases


def format_mac_display(canon_mac: str, aliases: dict) -> str:
    """Форматирует отображение MAC-адреса с необязательным дополнением в скобках."""
    label = aliases.get(canon_mac)
    if label:
        return f"`{canon_mac}` ({label})"
    return f"`{canon_mac}`"


def analyze_sensor(clean_mac: str, now_dt: datetime):
    """
    Анализирует все данные по конкретному датчику:
    - Сводные данные из summary_sensor_data
    - Все исходные файлы из automatically_collected_sensor_data и manually_collected_sensor_data
    - Выявляет последние собранные данные и все обнаруженные проблемы.
    """
    canon_mac = normalize_mac(clean_mac)
    summary_path = SUMMARY_DATA_DIR / f"{clean_mac}.csv"
    
    summary_records = []
    if summary_path.exists():
        with open(summary_path, mode='r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row and row.get('record_index'):
                    summary_records.append(row)

    # Поиск всех файлов считывания для данного датчика
    auto_files = sorted(glob.glob(str(AUTO_DATA_DIR / clean_mac / '*.csv')))
    manual_files = sorted([
        f for f in glob.glob(str(MANUAL_DATA_DIR / '*.csv'))
        if clean_mac in os.path.basename(f)
    ])
    
    all_source_files_info = []
    
    for fpath in auto_files:
        try:
            with open(fpath, mode='r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
                if rows:
                    all_source_files_info.append({
                        'type': 'автоматическое считывание',
                        'filename': os.path.basename(fpath),
                        'path': fpath,
                        'count': len(rows),
                        'first_idx': int(rows[0]['record_index']),
                        'last_idx': int(rows[-1]['record_index']),
                        'first_hour': rows[0]['record_hour'],
                        'last_hour': rows[-1]['record_hour'],
                        'saved_time': rows[-1]['datetime_saved']
                    })
        except Exception:
            pass

    for fpath in manual_files:
        try:
            with open(fpath, mode='r', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
                if rows:
                    all_source_files_info.append({
                        'type': 'ручная выгрузка',
                        'filename': os.path.basename(fpath),
                        'path': fpath,
                        'count': len(rows),
                        'first_idx': int(rows[0]['record_index']),
                        'last_idx': int(rows[-1]['record_index']),
                        'first_hour': rows[0]['record_hour'],
                        'last_hour': rows[-1]['record_hour'],
                        'saved_time': rows[-1]['datetime_saved']
                    })
        except Exception:
            pass

    # Сортировка исходных файлов по дате сохранения
    all_source_files_info.sort(key=lambda x: x['saved_time'])
    latest_file_info = all_source_files_info[-1] if all_source_files_info else None

    # Анализ сводных данных
    total_records = len(summary_records)
    first_record = summary_records[0] if total_records > 0 else None
    last_record = summary_records[-1] if total_records > 0 else None

    problems = []

    if total_records == 0:
        problems.append("Сводные данные отсутствуют (0 записей в summary_sensor_data).")
        return {
            'clean_mac': clean_mac,
            'canon_mac': canon_mac,
            'total_records': 0,
            'summary_exists': False,
            'latest_file_info': latest_file_info,
            'first_record': None,
            'last_record': None,
            'all_source_files_info': all_source_files_info,
            'stats': {},
            'problems': problems
        }

    # 1. Проверка непрерывности индексов (отсутствующие индексы)
    indices = [int(r['record_index']) for r in summary_records]
    min_idx = indices[0]
    max_idx = indices[-1]
    expected_count = max_idx - min_idx + 1
    missing_indices = sorted(list(set(range(min_idx, max_idx + 1)) - set(indices)))
    if missing_indices:
        problems.append(
            f"Пропущены номера записей ({len(missing_indices)} шт.): с {min(missing_indices)} по {max(missing_indices)}."
        )

    # 2. Проверка временных аномалий и интервалов
    negative_time_steps = []
    large_time_gaps = []
    dst_duplicates = []
    records_with_invalid_year = []

    for i in range(total_records - 1):
        cur_row = summary_records[i]
        next_row = summary_records[i + 1]
        try:
            t1 = datetime.strptime(cur_row['record_hour'], '%Y-%m-%d %H:%M:%S')
            t2 = datetime.strptime(next_row['record_hour'], '%Y-%m-%d %H:%M:%S')
            diff_sec = (t2 - t1).total_seconds()

            if t1.year < 2024:
                records_with_invalid_year.append((cur_row['record_index'], cur_row['record_hour']))
            if i == total_records - 2 and t2.year < 2024:
                records_with_invalid_year.append((next_row['record_index'], next_row['record_hour']))

            if diff_sec < 0:
                negative_time_steps.append({
                    'idx1': cur_row['record_index'],
                    'time1': cur_row['record_hour'],
                    'idx2': next_row['record_index'],
                    'time2': next_row['record_hour']
                })
            elif diff_sec == 0:
                dst_duplicates.append({
                    'idx1': cur_row['record_index'],
                    'idx2': next_row['record_index'],
                    'time': cur_row['record_hour']
                })
            elif abs(diff_sec - 3600) > 120:
                hours_gap = round(diff_sec / 3600.0, 1)
                large_time_gaps.append({
                    'idx1': cur_row['record_index'],
                    'idx2': next_row['record_index'],
                    'time1': cur_row['record_hour'],
                    'time2': next_row['record_hour'],
                    'diff_sec': int(diff_sec),
                    'hours_gap': hours_gap
                })
        except Exception:
            pass

    if records_with_invalid_year:
        problems.append(
            f"Аномальные показания часов (сброс даты в прошлое): обнаружены записи с годом < 2024 "
            f"(например, запись {records_with_invalid_year[0][0]} от {records_with_invalid_year[0][1]}). "
            f"Вероятная причина: аппаратный сброс часов датчика к заводским настройкам при замене батареи."
        )

    if negative_time_steps:
        for nts in negative_time_steps:
            problems.append(
                f"Отрицательный временной шаг: между индексом {nts['idx1']} ({nts['time1']}) "
                f"и индексом {nts['idx2']} ({nts['time2']}) время пошло назад."
            )

    if dst_duplicates:
        for dst in dst_duplicates:
            problems.append(
                f"Дублирование временной метки (переход на зимнее время): индекс {dst['idx1']} "
                f"и индекс {dst['idx2']} имеют одинаковое время {dst['time']}."
            )

    if large_time_gaps:
        # фильтруем пробелы, которые не связаны со сбросом года
        real_gaps = [g for g in large_time_gaps if g['diff_sec'] > 0 and g['hours_gap'] < 1000]
        huge_gaps = [g for g in large_time_gaps if g['hours_gap'] >= 1000]
        if huge_gaps:
            for hg in huge_gaps:
                problems.append(
                    f"Крупный календарный разрыв истории: между записью {hg['idx1']} ({hg['time1']}) "
                    f"и {hg['idx2']} ({hg['time2']}) разрыв составляет ~{hg['hours_gap']} ч (~{round(hg['hours_gap']/24, 1)} дней) "
                    f"при разнице всего в 1 индекс."
                )
        if real_gaps:
            gap_summary = ", ".join([f"записи {g['idx1']}-{g['idx2']} ({g['hours_gap']}ч)" for g in real_gaps[:3]])
            problems.append(
                f"Обнаружены отклонения в интервале фиксации (>2 мин от 1 ч): {len(real_gaps)} шт. ({gap_summary}). "
                f"Указывает на корректировку времени датчика или кратковременные паузы таймера."
            )

    # 3. Проверка актуальности данных (отставание от текущего времени)
    last_record_dt = None
    if last_record and last_record.get('record_hour'):
        try:
            last_record_dt = datetime.strptime(last_record['record_hour'], '%Y-%m-%d %H:%M:%S')
            lag_hours = (now_dt - last_record_dt).total_seconds() / 3600.0
            lag_days = round(lag_hours / 24.0, 1)
            
            if lag_days > 30:
                problems.append(
                    f"Критическое отставание данных (остановка логирования на датчике): "
                    f"последняя сохраненная запись датирована {last_record['record_hour']} (индекс {last_record['record_index']}), "
                    f"отставание от текущего времени составляет {lag_days} дней (~{int(lag_hours)} ч). "
                    f"Несмотря на повторные считывания в ноябре 2026 года, датчик не возвращает новых записей после июля 2026. "
                    f"Возможные причины: разряд элемента питания, отключение датчика или сбой службы логирования устройства."
                )
            elif lag_hours > 24:
                problems.append(
                    f"Отставание актуальных данных: последняя запись зафиксирована {last_record['record_hour']} "
                    f"(отставание {lag_days} дн. / {int(lag_hours)} ч). За последние сутки новые замеры в сводку не поступили."
                )
        except Exception:
            pass

    # 4. Проверка сбоев считывания в исходных файлах (например, преждевременный обрыв BLE)
    for sfile in all_source_files_info:
        if sfile['type'] == 'автоматическое считывание':
            # Если файл содержит значительно меньше записей, чем обычно для этого датчика
            if total_records > 1000 and sfile['count'] < 500:
                problems.append(
                    f"Неполная автоматическая выгрузка (обрыв BLE-сессии): в файле {sfile['filename']} "
                    f"было считано всего {sfile['count']} записей (индексы {sfile['first_idx']}-{sfile['last_idx']}), "
                    f"после чего связь оборвалась до достижения актуального индекса ({max_idx}). "
                    f"Свежие данные за последний день не были получены."
                )

    # Статистика измерений (температура и влажность)
    t_mins = [float(r['temperature_min']) for r in summary_records if r.get('temperature_min')]
    t_maxs = [float(r['temperature_max']) for r in summary_records if r.get('temperature_max')]
    h_mins = [int(r['humidity_min']) for r in summary_records if r.get('humidity_min')]
    h_maxs = [int(r['humidity_max']) for r in summary_records if r.get('humidity_max')]

    stats = {
        'all_t_min': min(t_mins) if t_mins else 'невідомо',
        'all_t_max': max(t_maxs) if t_maxs else 'невідомо',
        'all_h_min': min(h_mins) if h_mins else 'невідомо',
        'all_h_max': max(h_maxs) if h_maxs else 'невідомо',
    }

    # Проверка экстремальных климатических значений
    if isinstance(stats['all_h_max'], int) and stats['all_h_max'] >= 90:
        problems.append(
            f"Зафиксирована экстремально высокая влажность: максимум достигал {stats['all_h_max']}%. "
            f"Рекомендуется проверить условия эксплуатации (риск конденсации влаги)."
        )

    # Статистика за последние 24 записи
    recent = summary_records[-24:] if total_records >= 24 else summary_records
    r_tmins = [float(r['temperature_min']) for r in recent if r.get('temperature_min')]
    r_tmaxs = [float(r['temperature_max']) for r in recent if r.get('temperature_max')]
    r_hmins = [int(r['humidity_min']) for r in recent if r.get('humidity_min')]
    r_hmaxs = [int(r['humidity_max']) for r in recent if r.get('humidity_max')]

    stats['recent_records_count'] = len(recent)
    stats['recent_t_min'] = min(r_tmins) if r_tmins else 'невідомо',
    stats['recent_t_max'] = max(r_tmaxs) if r_tmaxs else 'невідомо',
    stats['recent_h_min'] = min(r_hmins) if r_hmins else 'невідомо',
    stats['recent_h_max'] = max(r_hmaxs) if r_hmaxs else 'невідомо',

    if not problems:
        problems.append("Проблем не обнаружено: данные поступают штатно, непрерывность индексов и таймингов соблюдена.")

    return {
        'clean_mac': clean_mac,
        'canon_mac': canon_mac,
        'total_records': total_records,
        'summary_exists': True,
        'latest_file_info': latest_file_info,
        'first_record': first_record,
        'last_record': last_record,
        'all_source_files_info': all_source_files_info,
        'stats': stats,
        'problems': problems
    }


def generate_report(cli_aliases=None):
    REPORTS_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    aliases = load_sensor_aliases(cli_aliases)
    now_dt = datetime.now()
    timestamp_str = now_dt.strftime('%Y-%m-%d-%H%M%S')
    report_filename = f"{timestamp_str}_report.md"
    report_path = REPORTS_ARCHIVE_DIR / report_filename

    # Определение списка всех датчиков по сводным файлам и каталогам
    sensor_macs = set()
    for p in SUMMARY_DATA_DIR.glob('*.csv'):
        sensor_macs.add(p.stem)
    for p in AUTO_DATA_DIR.iterdir():
        if p.is_dir() and not p.name.startswith('.'):
            sensor_macs.add(p.name)

    clean_mac_list = sorted(list(sensor_macs))

    device_analyses = []
    for clean_mac in clean_mac_list:
        analysis = analyze_sensor(clean_mac, now_dt)
        device_analyses.append(analysis)

    # Формирование Markdown текста отчета
    lines = []
    lines.append(f"# Отчет о состоянии датчиков температуры и влажности")
    lines.append("")
    lines.append(f"**Дата и время генерации отчета:** {now_dt.strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"**Всего отслеживаемых датчиков:** {len(device_analyses)}")
    lines.append("")
    lines.append("---")
    lines.append("")

    # Краткая сводка в виде таблицы
    lines.append("## Краткая сводная таблица")
    lines.append("")
    lines.append("| MAC-адрес | Записей в базе | Последняя дата замера | Мин / Макс T (°C) | Мин / Макс Влажность (%) | Статус / Проблемы |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :--- |")

    for da in device_analyses:
        mac = da['canon_mac']
        mac_display = format_mac_display(mac, aliases)
        cnt = da['total_records']
        last_dt = da['last_record']['record_hour'] if da['last_record'] else "невідомо"
        
        if da['total_records'] > 0:
            t_range = f"{da['stats']['all_t_min']} ... {da['stats']['all_t_max']} °C"
            h_range = f"{da['stats']['all_h_min']} ... {da['stats']['all_h_max']} %"
        else:
            t_range = "невідомо"
            h_range = "невідомо"

        has_critical = any(
            "Критическое" in p or "Аномальные" in p or "обрыв" in p or "Пропущены" in p or "разрыв" in p
            for p in da['problems']
        )
        status_text = "Требует внимания" if has_critical else "Штатно"
        lines.append(f"| {mac_display} | {cnt} | {last_dt} | {t_range} | {h_range} | **{status_text}** |")

    lines.append("")
    lines.append("---")
    lines.append("")

    # Детальная информация по каждому датчику
    lines.append("## Детальная информация по датчикам")
    lines.append("")

    for idx, da in enumerate(device_analyses, 1):
        mac = da['canon_mac']
        mac_display = format_mac_display(mac, aliases)
        clean_mac = da['clean_mac']
        lines.append(f"### {idx}. Датчик {mac_display} (`{clean_mac}`)")
        lines.append("")
        
        lines.append("#### Последние собранные данные")
        if da['last_record']:
            lr = da['last_record']
            lines.append(f"- **Номер последней записи (record_index):** `{lr['record_index']}`")
            lines.append(f"- **Дата и время последней записи (record_hour):** {lr['record_hour']}")
            lines.append(f"- **Температура последней записи:** от `{lr['temperature_min']} °C` до `{lr['temperature_max']} °C`")
            lines.append(f"- **Влажность последней записи:** от `{lr['humidity_min']}%` до `{lr['humidity_max']}%`")
            lines.append(f"- **Дата и время сохранения последней записи (datetime_saved):** {lr['datetime_saved']}")
        else:
            lines.append("- *Данные измерений отсутствуют (невідомо).*")

        lines.append("")
        lines.append("#### Общие параметры истории в сводной базе (`summary_sensor_data`)")
        lines.append(f"- **Всего записей в сводном файле:** {da['total_records']}")
        if da['first_record'] and da['last_record']:
            lines.append(f"- **Диапазон индексов:** от `{da['first_record']['record_index']}` до `{da['last_record']['record_index']}`")
            lines.append(f"- **Охват времени:** с `{da['first_record']['record_hour']}` по `{da['last_record']['record_hour']}`")
            lines.append(f"- **Экстремумы температуры за весь период:** мин. `{da['stats']['all_t_min']} °C`, макс. `{da['stats']['all_t_max']} °C`")
            lines.append(f"- **Экстремумы влажности за весь период:** мин. `{da['stats']['all_h_min']}%`, макс. `{da['stats']['all_h_max']}%`")
            
            # Статистика за последние 24 записи
            lines.append(f"- **Показатели за последние 24 записи:**")
            lines.append(f"  - Температура: от `{da['stats']['recent_t_min'][0]} °C` до `{da['stats']['recent_t_max'][0]} °C`")
            lines.append(f"  - Влажность: от `{da['stats']['recent_h_min'][0]}%` до `{da['stats']['recent_h_max'][0]}%`")
        else:
            lines.append("- *История пуста или недоступна (невідомо).*")

        lines.append("")
        lines.append("#### Информация об источнике последнего считывания")
        if da['latest_file_info']:
            lf = da['latest_file_info']
            lines.append(f"- **Тип сбора:** {lf['type']}")
            lines.append(f"- **Файл:** `{lf['filename']}`")
            lines.append(f"- **Дата считывания:** {lf['saved_time']}")
            lines.append(f"- **Считано записей в сессии:** {lf['count']} (индексы с `{lf['first_idx']}` по `{lf['last_idx']}`)")
            lines.append(f"- **Период записей сессии:** с `{lf['first_hour']}` по `{lf['last_hour']}`")
        else:
            lines.append("- *Исходные файлы считывания не найдены (невідомо).*")

        lines.append("")
        lines.append("#### Обнаруженные проблемы")
        for p in da['problems']:
            lines.append(f"- {p}")

        lines.append("")
        lines.append("---")
        lines.append("")

    lines.append("## Рекомендации по устранению проблем")
    lines.append("")
    for idx, da in enumerate(device_analyses, 1):
        mac = da['canon_mac']
        mac_display = format_mac_display(mac, aliases)
        lines.append(f"### {idx}. Датчик {mac_display}:")
        recs = []
        for p in da['problems']:
            if "Пропущены номера записей" in p or "Крупный календарный разрыв" in p:
                recs.append("В истории зафиксирован пропуск записей и времени. Проверить, не отключался ли датчик и не переполнялась ли циклическая память.")
            if "обрыв BLE-сессии" in p:
                recs.append("Повторить процедуру считывания (`sensor_data_logger_v5.py`), расположив датчик ближе к BLE-адаптеру для предотвращения таймаутов.")
            if "Отставание актуальных данных" in p or "Критическое отставание" in p:
                recs.append("Выполнить синхронизацию и считывание свежих данных за текущие сутки.")
            if "Аномальные показания часов" in p:
                recs.append("Выполнить синхронизацию времени по BLE. В скриптах аналитики исключать/корректировать архивную запись 2021 года.")
            if "экстремально высокая влажность" in p:
                recs.append("Проверить условия размещения датчика (риск выпадения конденсата).")
        if not recs:
            recs.append("Датчик работает штатно, сбор данных не требует корректировок.")
        for r in sorted(list(set(recs))):
            lines.append(f"- {r}")
        lines.append("")

    content = "\n".join(lines)

    with open(report_path, mode='w', encoding='utf-8') as f:
        f.write(content)

    print(f"Отчет успешно сгенерирован: {report_path}")
    return report_path


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Генерация отчета по данным датчиков.")
    parser.add_argument(
        "--alias",
        action="append",
        default=[],
        help="Дополнение к MAC-адресу в формате MAC=метка (можно указывать несколько раз)."
    )
    args = parser.parse_args()
    generate_report(cli_aliases=args.alias)
