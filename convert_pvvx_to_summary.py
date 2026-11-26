#!/usr/bin/env python3
"""
convert_pvvx_to_summary.py

Утилита для конвертации выгрузок истории Telink Flasher / pvvx (data.csv)
в канонический формат CSV проекта sensor_data_project (AGENTS.md).
"""

import csv
import sys
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
MANUAL_DIR = PROJECT_DIR / 'manually_collected_sensor_data'


def convert_pvvx_file(
    input_path: Path,
    output_path: Path,
    mac_address: str,
    start_record_index: int
):
    if not input_path.exists():
        print(f"Ошибка: входной файл {input_path} не существует.")
        return

    with open(input_path, 'r', encoding='utf-8') as f:
        lines = [line.strip() for line in f if line.strip()]

    if not lines:
        print("Файл пуст.")
        return

    # Пропуск заголовка
    raw_rows = []
    for line in lines[1:]:
        parts = line.split(';')
        if len(parts) >= 5 and parts[0].isdigit():
            raw_rows.append(parts)

    if not raw_rows:
        print("Не найдено корректных строк данных.")
        return

    # Проверка на артефакт в первой строке (дубликат строки 7/8, выбивающийся по времени)
    if len(raw_rows) > 7 and int(raw_rows[0][0]) > int(raw_rows[1][0]) and raw_rows[0] in raw_rows[1:10]:
        print("Обнаружен и исключен артефакт Telink (повтор в первой строке).")
        raw_rows = raw_rows[1:]

    dt_saved = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with open(output_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([
            'mac_address',
            'record_index',
            'record_hour',
            'temperature_min',
            'temperature_max',
            'humidity_min',
            'humidity_max',
            'datetime_saved'
        ])

        current_idx = start_record_index
        for parts in raw_rows:
            ts_ms = int(parts[0])
            dt_hour = datetime.fromtimestamp(ts_ms / 1000.0).strftime('%Y-%m-%d %H:%M:%S')
            t_min = f"{float(parts[1]):.1f}"
            t_max = f"{float(parts[2]):.1f}"
            h_min = int(parts[3])
            h_max = int(parts[4])

            writer.writerow([
                mac_address,
                current_idx,
                dt_hour,
                t_min,
                t_max,
                h_min,
                h_max,
                dt_saved
            ])
            current_idx += 1

    print(f"Успешно конвертировано {len(raw_rows)} записей в {output_path}")


if __name__ == '__main__':
    # Если переданы аргументы: src, dst, mac, start_idx
    if len(sys.argv) >= 5:
        src = Path(sys.argv[1])
        dst = Path(sys.argv[2])
        mac = sys.argv[3]
        start_idx = int(sys.argv[4])
        convert_pvvx_file(src, dst, mac, start_idx)
    else:
        # Автоматическая конвертация обнаруженных файлов Telink в manually_collected_sensor_data
        for p in MANUAL_DIR.glob('*.csv'):
            with open(p, 'r', encoding='utf-8') as f:
                first_line = f.readline()
            if ';' in first_line and ('Time-Data' in first_line or 'T1;T2' in first_line):
                import re
                mac_m = re.search(r'(A4[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2}[_-][0-9A-Fa-f]{2})', p.name)
                if mac_m:
                    norm_mac = mac_m.group(1).replace('_', ':').upper()
                    clean_mac = norm_mac.replace(':', '_')
                    # Дата из имени файла или текущая
                    date_m = re.search(r'(\d{4}-\d{2}-\d{2})', p.name)
                    dt_prefix = date_m.group(1) if date_m else datetime.now().strftime('%Y-%m-%d')
                    target = MANUAL_DIR / f"{dt_prefix}-{clean_mac}.csv"
                    print(f"Конвертация {p.name} -> {target.name} (MAC: {norm_mac})...")
                    convert_pvvx_file(p, target, norm_mac, 0)
