import argparse
import asyncio
import csv
from datetime import datetime
import logging
import os
from pathlib import Path
import struct
import sys
import time

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from tqdm.auto import tqdm

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s:%(name)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# UUID GATT-характеристик термометров Xiaomi (LYWSD03MMC и LYWSD02MMC)
TIME_CHAR_UUID = 'ebe0ccb7-7a0a-4b0c-8a1a-6ff2997da3a6'
LAST_INDEX_CHAR_UUID = 'ebe0ccb9-7a0a-4b0c-8a1a-6ff2997da3a6'
START_INDEX_CHAR_UUID = 'ebe0ccba-7a0a-4b0c-8a1a-6ff2997da3a6'
HISTORY_CHAR_UUID = 'ebe0ccbc-7a0a-4b0c-8a1a-6ff2997da3a6'
DIS_MODEL_UUID = '00002a24-0000-1000-8000-00805f9b34fb'

# Базовые директории проекта
PROJECT_DIR = Path(__file__).resolve().parent
AUTO_DATA_DIR = PROJECT_DIR / 'automatically_collected_sensor_data'
SUMMARY_DATA_DIR = PROJECT_DIR / 'summary_sensor_data'
MANUAL_DATA_DIR = PROJECT_DIR / 'manually_collected_sensor_data'
BASE_DATA_DIR = AUTO_DATA_DIR

SUPPORTED_MODELS = ['LYWSD03MMC', 'LYWSD02MMC', 'LYWSD03', 'LYWSD02']


def normalize_mac(mac: str) -> str:
    """Нормализует MAC-адрес к каноническому виду с двоеточиями: AA:BB:CC:DD:EE:FF."""
    return mac.strip().replace('_', ':').replace('-', ':').upper()


def get_clean_mac(mac: str) -> str:
    """Возвращает безопасный для файловой системы вид MAC-адреса с подчеркиваниями: AA_BB_CC_DD_EE_FF."""
    return normalize_mac(mac).replace(':', '_')


async def load_data_for_device(mac: str, timeout_seconds: int = 90):
    """
    Подключается к датчику (LYWSD03MMC или LYWSD02MMC) по MAC-адресу,
    всегда считывает полную историю данных (начиная с индекса 0)
    независимо от состояния существующих файлов и сохраняет её в отдельный CSV-файл
    в папку automatically_collected_sensor_data/<clean_mac>/
    с именем <YYYY-MM-DD-HHMMSS-МАС_адрес>.csv в строгом соответствии с инструкцией.
    """
    ble_mac = normalize_mac(mac)
    clean_mac = get_clean_mac(mac)

    # Персональная папка датчика внутри automatically_collected_sensor_data
    device_dir = AUTO_DATA_DIR / clean_mac
    device_dir.mkdir(parents=True, exist_ok=True)

    dt_now = datetime.now()
    # Имя CSV-файла в формате <YYYY-MM-DD-HHMMSS-МАС_адрес>.csv
    csv_filename = f"{dt_now.strftime('%Y-%m-%d-%H%M%S')}-{clean_mac}.csv"
    csv_path = device_dir / csv_filename

    device_client = None
    for attempt in range(1, 4):
        try:
            logging.info(f'Подключение к устройству {ble_mac} (попытка {attempt}/3)...')
            client = BleakClient(ble_mac, timeout=25.0)
            await client.connect()
            if client.is_connected:
                device_client = client
                logging.info(f'Успешно подключено к {ble_mac}')
                break
        except Exception as conn_err:
            logging.warning(f'Попытка {attempt} подключения к {ble_mac} не удалась: {conn_err}')
            await asyncio.sleep(2.0)

    if not device_client or not device_client.is_connected:
        logging.error(f'Не удалось подключиться к {ble_mac} после 3 попыток.')
        return []

    try:
        # Чтение названия модели из GATT DIS
        try:
            model_bytes = await device_client.read_gatt_char(DIS_MODEL_UUID)
            model_name = model_bytes.decode('utf-8').strip('\x00').strip()
        except Exception:
            model_name = "Xiaomi Thermo"

        logging.info(f'Определена модель устройства {ble_mac}: {model_name}')

        # Чтение системного времени устройства
        time_device_binary = await device_client.read_gatt_char(TIME_CHAR_UUID)
        ts_device = struct.unpack_from("<i", time_device_binary)[0]
        dt_device = datetime.fromtimestamp(ts_device)
        timedelta_device = dt_now - dt_device
        logging.info(f'Время устройства {ble_mac}: {dt_device}')

        # Чтение индекса последней сохраненной записи
        last_record_idx_bin = await device_client.read_gatt_char(LAST_INDEX_CHAR_UUID)
        last_record_idx = struct.unpack_from("<ii", last_record_idx_bin)[0]
        logging.info(f'Для {ble_mac} индекс последней записи на датчике: {last_record_idx}')

        # Всегда скачиваем полные данные с начала (start_record_idx = 0)
        start_record_idx = 0
        expected_records = max(0, last_record_idx + 1)
        logging.info(f'Для {ble_mac} запускается полная выгрузка: ожидается ~{expected_records} записей (с {start_record_idx} по {last_record_idx})')

        hist_data = []
        data_loaded_event = asyncio.Event()
        new_records_count = 0
        skipped_duplicates_count = 0
        seen_session_indices = set()
        last_packet_time = time.time()
        csv_file = None

        tbar = tqdm(total=expected_records, desc=f"{ble_mac} ({model_name})")

        async def notification_handler_history(characteristic: BleakGATTCharacteristic, data: bytearray):
            nonlocal last_record_idx, new_records_count, skipped_duplicates_count, last_packet_time, csv_file
            last_packet_time = time.time()
            ts = int(time.time())
            hist_data.append((ts, ble_mac, data))

            record_idx, ts_rec, temp_max, humidity_max, temp_min, humidity_min = struct.unpack_from("<iihbhb", data)

            # Исключение повторных пакетов внутри одной сессии считывания
            if record_idx in seen_session_indices:
                skipped_duplicates_count += 1
            else:
                seen_session_indices.add(record_idx)
                dt_hour = datetime.fromtimestamp(ts_rec) + timedelta_device
                dt_hour_str = dt_hour.strftime('%Y-%m-%d %H:%M:%S')
                dt_time_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

                # Создаем файл и заголовок при поступлении первой записи
                if csv_file is None:
                    csv_file = open(csv_path, 'w', encoding='utf-8')
                    csv_file.write('mac_address,record_index,record_hour,temperature_min,temperature_max,humidity_min,humidity_max,datetime_saved\n')

                temp_min_c = round(temp_min / 10.0, 1)
                temp_max_c = round(temp_max / 10.0, 1)
                csv_file.write(f'{ble_mac},{record_idx},{dt_hour_str},{temp_min_c},{temp_max_c},{humidity_min},{humidity_max},{dt_time_str}\n')
                csv_file.flush()
                new_records_count += 1

            tbar.update(1)

            if record_idx >= last_record_idx:
                logging.info(f'Получена последняя запись {record_idx} для {ble_mac}')
                data_loaded_event.set()

        try:
            await device_client.start_notify(HISTORY_CHAR_UUID, notification_handler_history)
            logging.info(f'Подписка на поток данных {ble_mac} активирована')

            # Отправка датчику запроса на начало передачи со start_record_idx (0)
            try:
                await device_client.write_gatt_char(START_INDEX_CHAR_UUID, struct.pack("<I", start_record_idx))
                logging.info(f'Запрошена полная передача данных с {ble_mac} начиная с индекса {start_record_idx}')
            except Exception as e:
                logging.warning(f'Не удалось записать стартовый индекс в {START_INDEX_CHAR_UUID}: {e}')

            # Динамический таймаут и контроль неактивности (inactivity timeout)
            inactivity_timeout = 45.0
            max_session_timeout = max(timeout_seconds, int(expected_records / 8) + 60)
            session_start_time = time.time()

            while not data_loaded_event.is_set():
                try:
                    await asyncio.wait_for(data_loaded_event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass

                now = time.time()
                # Если данные уже поступали, но затем прекратились более чем на 15 секунд
                if (new_records_count > 0 or skipped_duplicates_count > 0) and (now - last_packet_time) > inactivity_timeout:
                    logging.info(f'Поток данных с {ble_mac} завершился (нет новых пакетов более {inactivity_timeout}с).')
                    break
                # Превышен предельный таймаут всей сессии
                if (now - session_start_time) > max_session_timeout:
                    logging.warning(f'Превышен максимальный лимит времени ({max_session_timeout}с) для {ble_mac}.')
                    break
        finally:
            try:
                await device_client.stop_notify(HISTORY_CHAR_UUID)
            except Exception:
                pass
            tbar.close()
            if csv_file is not None:
                csv_file.close()

        if new_records_count > 0:
            logging.info(f'Завершена передача данных с {ble_mac}. Сохранено записей: {new_records_count} в {csv_filename}')
        else:
            logging.info(f'Сессия с {ble_mac} завершена. Новых записей не поступало.')

        return hist_data
    finally:
        await device_client.disconnect()


async def run_monthly_fetch(target_devices=None, scan_timeout=20):
    """
    Запускает считывание данных для датчиков LYWSD03MMC и LYWSD02MMC.
    target_devices может содержать список MAC-адресов.
    Если не задан, выполняется автопоиск устройств в BLE-эфире.
    """
    if target_devices is None or len(target_devices) == 0:
        bs = BleakScanner()
        logging.info(f"Сканирование BLE-эфира ({scan_timeout} сек) для поиска LYWSD03MMC и LYWSD02MMC...")
        discovered = await bs.discover(timeout=scan_timeout)

        target_devices = []
        for d in discovered:
            if d.name and any(m in d.name for m in SUPPORTED_MODELS):
                target_devices.append(d.address)

        logging.info(f"Обнаружено подходящих датчиков: {len(target_devices)}")

    for dev in target_devices:
        mac = dev[0] if isinstance(dev, (list, tuple)) else dev
        try:
            await load_data_for_device(mac)
        except Exception as e:
            logging.error(f"Не удалось выгрузить данные с {mac}: {e}")


# Псевдоним для удобства
run_sensor_data_logger = run_monthly_fetch


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Автоматическое считывание данных с датчиков температуры и влажности.")
    parser.add_argument("macs", nargs="*", help="MAC-адреса датчиков (если не указаны, берутся из MY_SENSORS или запускается автопоиск)")
    parser.add_argument("--scan-timeout", type=int, default=20, help="Время сканирования BLE-эфира (сек, по умолчанию 20)")
    args = parser.parse_args()

    # Укажите MAC-адреса ваших датчиков (или оставьте пустым для автопоиска/передачи через аргументы командной строки)
    MY_SENSORS = [
        # "A4:C1:38:XX:XX:XX",
    ]

    selected_devices = args.macs if args.macs else MY_SENSORS
    asyncio.run(run_monthly_fetch(target_devices=selected_devices, scan_timeout=args.scan_timeout))
