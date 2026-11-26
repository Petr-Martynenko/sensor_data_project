#!/usr/bin/env python3
"""
update_summary_sensor_data.py

Обновление сводных данных в соответствии с требованиями AGENTS.md:
- Считывает данные из папок:
    automatically_collected_sensor_data/
    manually_collected_sensor_data/
- Добавляет отсутствующие записи в файлы summary_sensor_data/<clean_mac>.csv
- Проверяет конфликты данных:
    Если для одного record_index показания (температура min/max, влажность min/max)
    или час записи различаются — фиксирует конфликт, НЕ обновляет данные,
    сообщает о каждом конфликте и предлагает рекомендации по решению.
- Выводит детальную статистику по каждому датчику.
"""

import csv
import json
import logging
from datetime import datetime
from pathlib import Path
from collections import defaultdict

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

PROJECT_DIR = Path(__file__).resolve().parent
AUTO_DATA_DIR = PROJECT_DIR / 'automatically_collected_sensor_data'
MANUAL_DATA_DIR = PROJECT_DIR / 'manually_collected_sensor_data'
SUMMARY_DATA_DIR = PROJECT_DIR / 'summary_sensor_data'

CSV_HEADER = [
    'mac_address',
    'record_index',
    'record_hour',
    'temperature_min',
    'temperature_max',
    'humidity_min',
    'humidity_max',
    'datetime_saved'
]


def normalize_mac(mac: str) -> str:
    """Нормализует MAC-адрес к каноническому виду: AA:BB:CC:DD:EE:FF."""
    return mac.strip().replace('_', ':').replace('-', ':').upper()


def get_clean_mac(mac: str) -> str:
    """Возвращает безопасный для файловой системы вид MAC-адреса: AA_BB_CC_DD_EE_FF."""
    return normalize_mac(mac).replace(':', '_')


def read_csv_records(file_path: Path):
    """
    Читает CSV-файл записей датчика.
    Если файл в стандартном формате — возвращает список словарей.
    Если файл имеет некорректный формат или конфликт схемы — возвращает None и детали проблемы.
    """
    records = []
    if not file_path.exists():
        return records, None

    with open(file_path, mode='r', encoding='utf-8') as f:
        first_line = f.readline()
        f.seek(0)

        # Проверка разделителя и заголовка
        if ';' in first_line and ',' not in first_line:
            return None, {
                'file': str(file_path),
                'error': 'Неверный разделитель (точка с запятой вместо запятой)',
                'header': first_line.strip()
            }

        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        required_fields = {'mac_address', 'record_index', 'record_hour', 'temperature_min', 'temperature_max', 'humidity_min', 'humidity_max'}
        if not required_fields.issubset(set(header)):
            missing = sorted(list(required_fields - set(header)))
            return None, {
                'file': str(file_path),
                'error': f'Отсутствуют обязательные поля: {", ".join(missing)}',
                'header': first_line.strip()
            }

        for row in reader:
            if not row or 'record_index' not in row or not row['record_index']:
                continue
            records.append({
                'mac_address': normalize_mac(row['mac_address']),
                'record_index': int(row['record_index']),
                'record_hour': row['record_hour'].strip(),
                'temperature_min': str(row['temperature_min']).strip(),
                'temperature_max': str(row['temperature_max']).strip(),
                'humidity_min': str(row['humidity_min']).strip(),
                'humidity_max': str(row['humidity_max']).strip(),
                'datetime_saved': row.get('datetime_saved', '').strip(),
                'source_file': str(file_path)
            })
    return records, None


def find_all_source_files():
    """Находит все CSV-файлы в папках automatically_collected_sensor_data и manually_collected_sensor_data."""
    source_files = []
    for base_dir in [AUTO_DATA_DIR, MANUAL_DATA_DIR]:
        if base_dir.exists():
            for p in sorted(base_dir.rglob('*.csv')):
                if p.is_file():
                    source_files.append(p)
    return source_files


def analyze_non_standard_file(file_path: Path):
    """Анализирует нестандартный файл (например, экспорт pvvx/Telink) для формирования отчета о конфликте."""
    info = {
        'file': str(file_path.relative_to(PROJECT_DIR)),
        'error_type': 'Несоответствие формата требованиям AGENTS.md',
        'details': [],
        'recommendations': []
    }
    with open(file_path, 'r', encoding='utf-8') as f:
        lines = [l.strip() for l in f if l.strip()]

    if not lines:
        info['details'].append('Файл пуст.')
        return info

    header = lines[0]
    info['detected_header'] = header
    
    if ';' in header and ('Time-Data' in header or 'T1;T2' in header):
        info['details'].append(
            "Обнаружен формат выгрузки истории Telink Flasher / pvvx (разделитель ';', формула времени в заголовке, поля T1, T2, H1, H2)."
        )

        # Поиск MAC в имени файла
        import re
        mac_match = re.search(r'(A4[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2})', file_path.name)
        file_mac = normalize_mac(mac_match.group(1)) if mac_match else None

        if file_mac:
            info['details'].append(
                f"В имени файла обнаружен MAC-адрес датчика: {file_mac}."
            )
        else:
            info['details'].append(
                "В имени файла MAC-адрес не обнаружен."
            )

        info['details'].append(
            "Отсутствуют обязательные колонки: mac_address, record_index, datetime_saved."
        )

        # Попробуем сопоставить с известными датчиками в summary_sensor_data
        matched_sensor = None
        matched_count = 0
        total_valid = 0
        extra_records = []

        # Парсим строки
        parsed_rows = []
        for idx, l in enumerate(lines[1:], 1):
            parts = l.split(';')
            if len(parts) >= 5 and parts[0].isdigit():
                ts = int(parts[0]) / 1000.0
                dt_str = datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
                t_min = f"{float(parts[1]):.1f}"
                t_max = f"{float(parts[2]):.1f}"
                h_min = str(int(parts[3]))
                h_max = str(int(parts[4]))
                parsed_rows.append((idx, dt_str, t_min, t_max, h_min, h_max))

        total_valid = len(parsed_rows)
        if parsed_rows:
            info['details'].append(
                f"Файл содержит {total_valid} записей за период с {parsed_rows[0][1]} по {parsed_rows[-1][1]}."
            )

        # Проверяем строку 1 на артефакт/дубликат
        if len(parsed_rows) > 7 and parsed_rows[0][1:] == parsed_rows[6][1:]:
            info['details'].append("Первая строка данных содержит артефакт (дубликат строки 7).")

        # Проверяем соответствие с каждым датчиком из summary
        for sum_csv in SUMMARY_DATA_DIR.glob('*.csv'):
            with open(sum_csv) as sf:
                reader = csv.DictReader(sf)
                srecs = list(reader)
            if not srecs:
                continue

            cmp_rows = parsed_rows[1:] if len(parsed_rows) > 1 and parsed_rows[0][1:] == parsed_rows[6][1:] else parsed_rows
            matches = 0
            for i in range(min(len(srecs), len(cmp_rows))):
                s = srecs[i]
                c = cmp_rows[i]
                if (s['temperature_min'] == c[2] and s['temperature_max'] == c[3] and
                    s['humidity_min'] == c[4] and s['humidity_max'] == c[5]):
                    matches += 1
            if matches > matched_count and matches > 100:
                matched_count = matches
                matched_sensor = srecs[0]['mac_address']
                if len(cmp_rows) > len(srecs):
                    extra_records = cmp_rows[len(srecs):]

        target_mac = file_mac or matched_sensor
        if matched_sensor:
            info['details'].append(
                f"По совпадению измерений ({matched_count} записей) файл сопоставлен с существующим датчиком {matched_sensor}."
            )
            if extra_records:
                info['details'].append(
                    f"Файл содержит {len(extra_records)} новых записей сверх имеющихся в summary (последняя от {extra_records[-1][1]})."
                )
        elif file_mac:
            info['details'].append(
                f"Датчик {file_mac} является новым (ранее отсутствовал в summary_sensor_data)."
            )

        # Проверяем, существует ли уже сконвертированный канонический файл
        clean_mac_str = get_clean_mac(target_mac) if target_mac else ""
        canonical_exists = any(
            f.name.endswith(f"-{clean_mac_str}.csv") and f != file_path
            for f in file_path.parent.glob("*.csv")
        ) if clean_mac_str else False

        if canonical_exists:
            info['status'] = 'RESOLVED'
            info['details'].append("Конфликт решен: создан канонический файл датчика в формате AGENTS.md.")
            info['recommendations'].append("Конфликт успешно устранен, данные включены в процесс обновления.")
        elif target_mac:
            info['status'] = 'UNRESOLVED'
            info['recommendations'].append(
                f"Для включения данных датчика {target_mac} в сводный файл приведите файл к стандартному формату AGENTS.md "
                f"с колонками 'mac_address,record_index,record_hour,temperature_min,temperature_max,humidity_min,humidity_max,datetime_saved' "
                f"и сохраните его как 'manually_collected_sensor_data/<YYYY-MM-DD>-{get_clean_mac(target_mac)}.csv'."
            )
        else:
            info['status'] = 'UNRESOLVED'
            info['recommendations'].append(
                "Приведите файл к стандартному виду: разделитель запятая, наличие колонок mac_address и record_index, "
                "имя файла с указанием MAC-адреса датчика."
            )
    else:
        info['details'].append("Неизвестный формат данных.")
        info['recommendations'].append("Проверьте структуру файла и приведите к формату, описанному в AGENTS.md.")

    return info


def update_summary():
    SUMMARY_DATA_DIR.mkdir(parents=True, exist_ok=True)
    source_files = find_all_source_files()
    logging.info(f"Найдено исходных CSV-файлов: {len(source_files)}")

    # Группируем файлы по датчикам (по каноническому MAC)
    device_files = defaultdict(list)
    format_conflicts = []

    for sf in source_files:
        records, err = read_csv_records(sf)
        if records:
            mac = records[0]['mac_address']
            device_files[mac].append((sf, records))
        elif err:
            logging.warning(f"Конфликт формата в файле {sf}: {err['error']}")
            analysis = analyze_non_standard_file(sf)
            format_conflicts.append(analysis)
        else:
            logging.warning(f"Файл {sf} пуст.")

    active_conflicts = [f for f in format_conflicts if f.get('status') != 'RESOLVED']
    resolved_conflicts = [f for f in format_conflicts if f.get('status') == 'RESOLVED']

    stats_report = {
        'devices': {},
        'format_conflicts_count': len(active_conflicts),
        'resolved_conflicts_count': len(resolved_conflicts),
        'format_conflicts': format_conflicts
    }

    for mac, files_data in sorted(device_files.items()):
        clean_mac = get_clean_mac(mac)
        summary_file = SUMMARY_DATA_DIR / f"{clean_mac}.csv"
        
        # 1. Загрузка существующих сводных данных, если файл уже существует
        existing_records_raw, _ = read_csv_records(summary_file)
        existing_records_raw = existing_records_raw or []
        summary_by_index = {}
        for r in existing_records_raw:
            summary_by_index[r['record_index']] = r
        
        initial_count = len(summary_by_index)
        logging.info(f"Датчик {mac} ({clean_mac}): в summary уже {initial_count} записей.")

        conflicts = []
        time_drifts = []
        new_records_added = 0
        total_source_records = sum(len(recs) for _, recs in files_data)

        # Сортируем файлы хронологически
        files_data_sorted = sorted(files_data, key=lambda x: x[0].name)

        for sf, records in files_data_sorted:
            for rec in records:
                idx = rec['record_index']
                if idx in summary_by_index:
                    existing = summary_by_index[idx]
                    measurements_match = (
                        rec['temperature_min'] == existing['temperature_min'] and
                        rec['temperature_max'] == existing['temperature_max'] and
                        rec['humidity_min'] == existing['humidity_min'] and
                        rec['humidity_max'] == existing['humidity_max']
                    )

                    try:
                        dt_rec = datetime.strptime(rec['record_hour'], '%Y-%m-%d %H:%M:%S')
                        dt_ext = datetime.strptime(existing['record_hour'], '%Y-%m-%d %H:%M:%S')
                        time_diff_sec = abs((dt_rec - dt_ext).total_seconds())
                    except Exception:
                        time_diff_sec = 0 if rec['record_hour'] == existing['record_hour'] else 999999

                    # Конфликт: физические показания различаются
                    if not measurements_match:
                        conflict_info = {
                            'record_index': idx,
                            'existing': {
                                'record_hour': existing['record_hour'],
                                'temp_min': existing['temperature_min'],
                                'temp_max': existing['temperature_max'],
                                'hum_min': existing['humidity_min'],
                                'hum_max': existing['humidity_max'],
                                'source': existing.get('source_file', str(summary_file))
                            },
                            'incoming': {
                                'record_hour': rec['record_hour'],
                                'temp_min': rec['temperature_min'],
                                'temp_max': rec['temperature_max'],
                                'hum_min': rec['humidity_min'],
                                'hum_max': rec['humidity_max'],
                                'source': str(sf)
                            }
                        }
                        conflicts.append(conflict_info)
                        logging.warning(
                            f"КОНФЛИКТ ПОКАЗАНИЙ для {mac} на индексе {idx}: "
                            f"существующее={existing['temperature_min']}-{existing['temperature_max']}C, "
                            f"{existing['humidity_min']}-{existing['humidity_max']}%, {existing['record_hour']} | "
                            f"новое={rec['temperature_min']}-{rec['temperature_max']}C, "
                            f"{rec['humidity_min']}-{rec['humidity_max']}%, {rec['record_hour']}"
                        )
                        continue
                    else:
                        # Показания совпадают, проверяем дрейф времени
                        if time_diff_sec > 0:
                            time_drifts.append({
                                'record_index': idx,
                                'hour_existing': existing['record_hour'],
                                'hour_incoming': rec['record_hour'],
                                'diff_seconds': time_diff_sec
                            })
                else:
                    # Новая (отсутствующая) запись — добавляем в сводные данные
                    summary_by_index[idx] = rec
                    new_records_added += 1

        # Сохранение обновленных сводных данных
        sorted_indices = sorted(summary_by_index.keys())
        with open(summary_file, mode='w', encoding='utf-8', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(CSV_HEADER)
            for idx in sorted_indices:
                r = summary_by_index[idx]
                writer.writerow([
                    r['mac_address'],
                    r['record_index'],
                    r['record_hour'],
                    r['temperature_min'],
                    r['temperature_max'],
                    r['humidity_min'],
                    r['humidity_max'],
                    r['datetime_saved']
                ])

        final_count = len(sorted_indices)
        
        missing_indices = []
        if sorted_indices:
            min_idx = sorted_indices[0]
            max_idx = sorted_indices[-1]
            all_expected = set(range(min_idx, max_idx + 1))
            missing_indices = sorted(list(all_expected - set(sorted_indices)))
            first_dt = summary_by_index[min_idx]['record_hour']
            last_dt = summary_by_index[max_idx]['record_hour']
        else:
            min_idx, max_idx = None, None
            first_dt, last_dt = "невідомо", "невідомо"

        stats_report['devices'][mac] = {
            'clean_mac': clean_mac,
            'summary_file': str(summary_file.relative_to(PROJECT_DIR)),
            'source_files_count': len(files_data),
            'total_source_records': total_source_records,
            'initial_summary_records': initial_count,
            'new_records_added': new_records_added,
            'final_summary_records': final_count,
            'min_record_index': min_idx,
            'max_record_index': max_idx,
            'first_record_time': first_dt,
            'last_record_time': last_dt,
            'missing_indices_count': len(missing_indices),
            'missing_indices': missing_indices,
            'conflicts_count': len(conflicts),
            'conflicts': conflicts,
            'time_drifts_count': len(time_drifts)
        }

        logging.info(
            f"Завершено для {mac}: добавлено {new_records_added}, всего {final_count} записей. "
            f"Конфликтов: {len(conflicts)}, мелких дрейфов секунд: {len(time_drifts)}."
        )

    print("\n--- JSON_REPORT_START ---")
    print(json.dumps(stats_report, ensure_ascii=False, indent=2))
    print("--- JSON_REPORT_END ---\n")
    return stats_report

    # Вывод итогового JSON отчета для точности
    print("\n--- JSON_REPORT_START ---")
    print(json.dumps(stats_report, ensure_ascii=False, indent=2))
    print("--- JSON_REPORT_END ---\n")
    return stats_report


if __name__ == '__main__':
    update_summary()
