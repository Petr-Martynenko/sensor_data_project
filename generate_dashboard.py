#!/usr/bin/env python3
"""
generate_dashboard.py

Генерация интерактивного дашборда по образцу interactive_sensor_data_dashboard.html
в соответствии с правилами и требованиями AGENTS.md:
- Считывает данные из папки summary_sensor_data.
- Создает в папке dashboard_archive подпапку с именем <YYYY-MM-DD-HHMMSS>,
  содержащую текущий дашборд.
- Обновляет текущий interactive_sensor_data_dashboard.html в корне проекта.
- В дашборде содержится краткая аналитика для каждого датчика, график показаний от времени,
  график показаний от номера записи, фильтры, зум, поиск и интерактивная таблица.
- Строго соблюдает правила проекта:
  - ничего не удаляет;
  - не выдумывает цифр: все метрики вычисляет строго скриптом;
  - если данных нет, указывает "невідомо";
  - работает автономно, офлайн, только с локальными файлами.
"""

import csv
import glob
import json
import os
import re
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
SUMMARY_DIR = PROJECT_DIR / 'summary_sensor_data'
DASHBOARD_ARCHIVE_DIR = PROJECT_DIR / 'dashboard_archive'
MAIN_DASHBOARD_FILE = PROJECT_DIR / 'interactive_sensor_data_dashboard.html'
TEMPLATE_HTML_FILE = PROJECT_DIR / 'dashboard_template_html.txt'
TEMPLATE_JS_FILE = PROJECT_DIR / 'dashboard_template_js.txt'


def normalize_mac(clean_mac: str) -> str:
    """Преобразует имя файла датчика вида AA_BB_CC_DD_EE_FF в канонический MAC AA:BB:CC:DD:EE:FF."""
    return clean_mac.replace('_', ':')


def load_templates():
    """Загружает шаблоны разметки и скрипта."""
    if TEMPLATE_HTML_FILE.exists() and TEMPLATE_JS_FILE.exists():
        with open(TEMPLATE_HTML_FILE, 'r', encoding='utf-8') as f:
            html_prefix = f.read()
        with open(TEMPLATE_JS_FILE, 'r', encoding='utf-8') as f:
            js_suffix = f.read()
        return html_prefix, js_suffix
    elif MAIN_DASHBOARD_FILE.exists():
        with open(MAIN_DASHBOARD_FILE, 'r', encoding='utf-8') as f:
            content = f.read()
        idx = content.find('const APP_DATA = ')
        end_idx = content.find(';\n', idx)
        if idx != -1 and end_idx != -1:
            html_prefix = content[:idx]
            js_suffix = content[end_idx:]
            return html_prefix, js_suffix

    raise FileNotFoundError("Не найден шаблон дашборда (interactive_sensor_data_dashboard.html или файлы шаблонов).")


def build_dashboard_data(now_dt: datetime):
    """
    Считывает файлы summary_sensor_data/*.csv и рассчитывает все структуры APP_DATA:
    - overall
    - sensors
    - daily
    - rows
    - index_series
    """
    csv_files = sorted(glob.glob(str(SUMMARY_DIR / '*.csv')))
    if not csv_files:
        raise ValueError(f"В папке {SUMMARY_DIR} не найдено CSV файлов для дашборда.")

    sensors = []
    all_rows = []
    daily = {}
    index_series = {}

    total_t_min = float('inf')
    total_t_max = float('-inf')
    total_h_min = float('inf')
    total_h_max = float('-inf')
    total_records = 0

    active_count = 0
    offline_count = 0
    warning_count = 0

    for s_idx, fpath_str in enumerate(csv_files):
        fpath = Path(fpath_str)
        fname = fpath.name
        clean_mac = fpath.stem
        canon_mac = normalize_mac(clean_mac)

        raw_rows = []
        with open(fpath, 'r', encoding='utf-8') as fp:
            reader = csv.DictReader(fp)
            for r in reader:
                if r and r.get('record_index') is not None and r.get('record_hour'):
                    raw_rows.append(r)

        if not raw_rows:
            sensors.append({
                'id': s_idx,
                'folder': f'sensor_{clean_mac}',
                'mac': canon_mac,
                'count': 0,
                'file': fname,
                'status_key': 'warning_offline',
                'status_text': 'Немає даних',
                'status_note': 'Файл порожній або відсутні коректні записи.',
                'first_record': 'невідомо',
                'last_record': 'невідомо',
                'first_saved': 'невідомо',
                'last_saved': 'невідомо',
                't_min': 'невідомо',
                't_max': 'невідомо',
                't_avg': 'невідомо',
                'h_min': 'невідомо',
                'h_max': 'невідомо',
                'h_avg': 'невідомо',
                'idx_min': 0,
                'idx_max': 0,
                'idx_count': 0,
                'gaps': [],
                'time_gaps': []
            })
            daily[str(s_idx)] = []
            index_series[str(s_idx)] = []
            offline_count += 1
            continue

        count = len(raw_rows)
        total_records += count

        parsed = []
        t_min_s = float('inf')
        t_max_s = float('-inf')
        h_min_s = float('inf')
        h_max_s = float('-inf')
        t_sum = 0.0
        h_sum = 0.0

        daily_groups = defaultdict(lambda: {
            't_min': float('inf'),
            't_max': float('-inf'),
            't_sum': 0.0,
            'h_min': float('inf'),
            'h_max': float('-inf'),
            'h_sum': 0.0,
            'count': 0
        })

        for r in raw_rows:
            rec_idx = int(r['record_index'])
            rec_hour = r['record_hour']
            t1 = float(r['temperature_min'])
            t2 = float(r['temperature_max'])
            h1 = int(r['humidity_min'])
            h2 = int(r['humidity_max'])
            dt_saved = r.get('datetime_saved', '')

            t_low = min(t1, t2)
            t_high = max(t1, t2)
            h_low = min(h1, h2)
            h_high = max(h1, h2)
            t_mid = round((t1 + t2) / 2.0, 1)
            h_mid = round((h1 + h2) / 2.0, 1)

            if t_low < t_min_s:
                t_min_s = t_low
            if t_high > t_max_s:
                t_max_s = t_high
            if h_low < h_min_s:
                h_min_s = h_low
            if h_high > h_max_s:
                h_max_s = h_high

            t_sum += t_mid
            h_sum += h_mid

            all_rows.append([s_idx, rec_idx, rec_hour, t1, t2, h1, h2, dt_saved])

            day_str = rec_hour[:10]
            dg = daily_groups[day_str]
            dg['count'] += 1
            if t_low < dg['t_min']:
                dg['t_min'] = t_low
            if t_high > dg['t_max']:
                dg['t_max'] = t_high
            if h_low < dg['h_min']:
                dg['h_min'] = h_low
            if h_high > dg['h_max']:
                dg['h_max'] = h_high
            dg['t_sum'] += t_mid
            dg['h_sum'] += h_mid

            parsed.append({
                'idx': rec_idx,
                'time': rec_hour,
                't_min': t1,
                't_max': t2,
                't_mid': t_mid,
                'h_min': h1,
                'h_max': h2,
                'saved': dt_saved
            })

        if t_min_s < total_t_min:
            total_t_min = t_min_s
        if t_max_s > total_t_max:
            total_t_max = t_max_s
        if h_min_s < total_h_min:
            total_h_min = h_min_s
        if h_max_s > total_h_max:
            total_h_max = h_max_s

        t_avg_s = round(t_sum / count, 1) if count else 0.0
        h_avg_s = round(h_sum / count, 1) if count else 0.0

        # Серия по индексам
        parsed.sort(key=lambda x: x['idx'])
        idx_min = parsed[0]['idx']
        idx_max = parsed[-1]['idx']
        idx_count = count

        idx_series_list = []
        idx_gaps = []
        for i, p in enumerate(parsed):
            idx_series_list.append([p['idx'], p['t_min'], p['t_max'], p['t_mid'], p['time']])
            if i < len(parsed) - 1:
                next_idx = parsed[i + 1]['idx']
                if next_idx - p['idx'] > 1:
                    idx_gaps.append({
                        'from_idx': p['idx'],
                        'to_idx': next_idx,
                        'missing_count': next_idx - p['idx'] - 1,
                        'from_time': p['time'],
                        'to_time': parsed[i + 1]['time']
                    })
        index_series[str(s_idx)] = idx_series_list

        # Хронологическая сортировка для проверки разрывов времени
        parsed_by_time = sorted(parsed, key=lambda x: x['time'])
        first_record = parsed_by_time[0]['time']
        last_record = parsed_by_time[-1]['time']
        first_saved = min((p['saved'] for p in parsed if p['saved']), default='невідомо')
        last_saved = max((p['saved'] for p in parsed if p['saved']), default='невідомо')

        time_gaps = []
        for i in range(len(parsed_by_time) - 1):
            try:
                t_dt1 = datetime.strptime(parsed_by_time[i]['time'], '%Y-%m-%d %H:%M:%S')
                t_dt2 = datetime.strptime(parsed_by_time[i + 1]['time'], '%Y-%m-%d %H:%M:%S')
                diff_sec = (t_dt2 - t_dt1).total_seconds()
                diff_h = diff_sec / 3600.0
                if diff_h > 24.0:
                    time_gaps.append({
                        'from_time': str(t_dt1),
                        'to_time': str(t_dt2),
                        'hours': round(diff_h, 1),
                        'days': round(diff_h / 24.0, 1)
                    })
            except Exception:
                pass

        # Агрегация по дням
        daily_list = []
        for day_str in sorted(daily_groups.keys()):
            dg = daily_groups[day_str]
            cnt = dg['count']
            daily_list.append([
                day_str,
                cnt,
                round(dg['t_min'], 1),
                round(dg['t_max'], 1),
                round(dg['t_sum'] / cnt, 1),
                dg['h_min'],
                dg['h_max'],
                round(dg['h_sum'] / cnt, 1)
            ])
        daily[str(s_idx)] = daily_list

        # Определение статуса датчика
        try:
            last_dt = datetime.strptime(last_record, '%Y-%m-%d %H:%M:%S')
            days_ago = (now_dt - last_dt).total_seconds() / 86400.0
        except Exception:
            days_ago = 0.0

        has_ancient_year = any(p['time'][:4] < '2024' for p in parsed[:5])

        if days_ago > 30.0:
            status_key = 'warning_offline'
            status_text = f'Зупинився (з {last_record[5:7]}.{last_record[:4]})'
            status_note = f'Останній вимір датований {last_record[:10]}. Потребує перевірки живлення або зчитування свіжої історії.'
            offline_count += 1
            warning_count += 1
        elif idx_gaps or time_gaps or has_ancient_year:
            status_key = 'warning_time'
            notes = []
            if idx_gaps:
                notes.append(f'{len(idx_gaps)} пропусків у нумерації записів')
            if time_gaps:
                notes.append(f'{len(time_gaps)} розривів у часі > 24г')
            if has_ancient_year:
                notes.append('апаратний збій дати в минуле (2021 р.)')
            status_text = 'Пропуски / Розриви' if idx_gaps else 'Розрив у часі'
            status_note = 'Виявлено: ' + ', '.join(notes) + '.'
            active_count += 1
            warning_count += 1
        else:
            status_key = 'normal'
            status_text = 'Активний'
            status_note = 'Отримує та записує показники в штатному режимі.'
            active_count += 1

        sensors.append({
            'id': s_idx,
            'folder': f'sensor_{clean_mac}',
            'mac': canon_mac,
            'count': count,
            'file': fname,
            'status_key': status_key,
            'status_text': status_text,
            'status_note': status_note,
            'first_record': first_record,
            'last_record': last_record,
            'first_saved': first_saved,
            'last_saved': last_saved,
            't_min': t_min_s,
            't_max': t_max_s,
            't_avg': t_avg_s,
            'h_min': h_min_s,
            'h_max': h_max_s,
            'h_avg': h_avg_s,
            'idx_min': idx_min,
            'idx_max': idx_max,
            'idx_count': idx_count,
            'gaps': idx_gaps,
            'time_gaps': time_gaps
        })

    summary_parts = []
    if active_count:
        summary_parts.append(f"{active_count} активних")
    if offline_count:
        summary_parts.append(f"{offline_count} офлайн")
    if warning_count:
        summary_parts.append(f"{warning_count} потребують уваги")
    status_summary = ', '.join(summary_parts) if summary_parts else "невідомо"

    overall = {
        'sensors_count': len(sensors),
        'total_records': total_records,
        'status_summary': status_summary,
        't_min': total_t_min if total_t_min != float('inf') else 0.0,
        't_max': total_t_max if total_t_max != float('-inf') else 0.0,
        'h_min': total_h_min if total_h_min != float('inf') else 0,
        'h_max': total_h_max if total_h_max != float('-inf') else 0,
        'generated_at': now_dt.strftime('%Y-%m-%d %H:%M:%S')
    }

    app_data = {
        'overall': overall,
        'sensors': sensors,
        'daily': daily,
        'rows': all_rows,
        'index_series': index_series
    }

    return app_data


def render_dashboard_html(app_data: dict, html_prefix: str, js_suffix: str) -> str:
    """Генерирует полный автономный HTML код интерактивного дашборда."""
    overall = app_data['overall']
    gen_time_str = overall['generated_at']

    # 1. Обновляем время генерации в заголовке
    rendered_prefix = re.sub(
        r'(<p>Аналітика температури та вологості на основі локальних CSV-файлів • Оновлено: )[^<]+(</p>)',
        rf'\g<1>{gen_time_str}\2',
        html_prefix
    )

    # 2. Обновляем блок KPI карточек
    kpi_block = f"""    <!-- KPI CARDS -->
    <div class="kpi-grid">
      <div class="kpi-card" style="--card-accent: var(--primary)">
        <div class="kpi-title">Всього вимірів у базі</div>
        <div class="kpi-val">{overall['total_records']:,}</div>
        <div class="kpi-sub">Зафіксовано по {overall['sensors_count']} датчиках</div>
      </div>
      <div class="kpi-card" style="--card-accent: var(--success)">
        <div class="kpi-title">Підключені детектори</div>
        <div class="kpi-val">{overall['sensors_count']} датчики</div>
        <div class="kpi-sub">{overall['status_summary']}</div>
      </div>
      <div class="kpi-card" style="--card-accent: var(--accent-temp)">
        <div class="kpi-title">Температурний діапазон</div>
        <div class="kpi-val">{overall['t_min']:.1f}°C ... {overall['t_max']:.1f}°C</div>
        <div class="kpi-sub">Екстремуми по всіх приладах</div>
      </div>
      <div class="kpi-card" style="--card-accent: var(--accent-hum)">
        <div class="kpi-title">Діапазон вологості</div>
        <div class="kpi-val">{overall['h_min']}% ... {overall['h_max']}%</div>
        <div class="kpi-sub">Вологість у приміщеннях</div>
      </div>
    </div>"""

    rendered_prefix = re.sub(
        r'<!-- KPI CARDS -->.*?</div>\s*</div>\s*(?=<!-- SENSORS LIST -->)',
        kpi_block + '\n\n    ',
        rendered_prefix,
        flags=re.DOTALL
    )

    # 3. Соединяем префикс, APP_DATA JSON и суффикс
    app_data_json = json.dumps(app_data, ensure_ascii=False)
    full_html = f"{rendered_prefix}const APP_DATA = {app_data_json};\n{js_suffix.lstrip(';')}"

    return full_html


def main():
    now_dt = datetime.now()
    timestamp_folder = now_dt.strftime('%Y-%m-%d-%H%M%S')

    print(f"=== Генерация дашборда: {timestamp_folder} ===")
    html_prefix, js_suffix = load_templates()

    app_data = build_dashboard_data(now_dt)
    overall = app_data['overall']
    print(f"Датчиков обработано: {overall['sensors_count']}")
    print(f"Всего измерений: {overall['total_records']:,}")
    print(f"Диапазон температур: {overall['t_min']}°C ... {overall['t_max']}°C")
    print(f"Диапазон влажности: {overall['h_min']}% ... {overall['h_max']}%")
    print(f"Статус: {overall['status_summary']}")

    full_html = render_dashboard_html(app_data, html_prefix, js_suffix)

    # 1. Создание подпапки в dashboard_archive по правилам AGENTS.md
    target_archive_dir = DASHBOARD_ARCHIVE_DIR / timestamp_folder
    target_archive_dir.mkdir(parents=True, exist_ok=True)

    archive_html_file = target_archive_dir / 'interactive_sensor_data_dashboard.html'
    archive_index_file = target_archive_dir / 'index.html'

    with open(archive_html_file, 'w', encoding='utf-8') as f:
        f.write(full_html)

    with open(archive_index_file, 'w', encoding='utf-8') as f:
        f.write(full_html)

    print(f"✓ Архивный дашборд сохранен: {archive_html_file}")
    print(f"✓ Индексная копия: {archive_index_file}")

    # 2. Обновление основного дашборда в корне проекта
    with open(MAIN_DASHBOARD_FILE, 'w', encoding='utf-8') as f:
        f.write(full_html)
    print(f"✓ Основной файл обновлен: {MAIN_DASHBOARD_FILE}")

    print("=== Генерация дашборда успешно завершена ===")


if __name__ == '__main__':
    main()
