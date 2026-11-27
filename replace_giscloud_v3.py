"""Prepare, replace and verify only the two explicitly authorized target layers."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import time
import threading

import requests
from openpyxl import load_workbook
import pyproj
from settings import (ROOT, CONFIG, WORK, INPUT as SOURCE, EXPORT, TARGETS,
                      MAIN_LAYER, ISOTOPE_LAYER, LAYER_ID, api_key, validate_targets)

BASE = 'https://api.giscloud.com/1'


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def rows(sheet):
    values = list(sheet.values)
    return [dict(zip(values[0], row)) for row in values[1:]]


def text(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(sep=' ', timespec='seconds')
    return str(value)


def prepare():
    validate_targets()
    if CONFIG.get('proj_data_dir'):
        pyproj.datadir.set_data_dir(CONFIG['proj_data_dir'])
    transform = pyproj.Transformer.from_crs(int(CONFIG.get('coordinate_epsg', 23035)), 4326, always_xy=True)
    candidates = list(SOURCE.glob(CONFIG.get('workbook_pattern', '*v3.xlsx')))
    if len(candidates) != 1:
        raise ValueError('Expected exactly one input workbook matching workbook_pattern')
    workbook = load_workbook(candidates[0], data_only=True)
    havza, isotopes = rows(workbook['Havza']), rows(workbook['İzotop'])
    by_code = {r['1. Dönem Kodu']: r for r in havza}
    if len(by_code) != len(havza) or None in by_code:
        raise ValueError('Havza first-period codes must be present and unique')
    original = {int(f['__id']): f for f in read(EXPORT/'features.json')}
    old_folders = read(EXPORT/'record_folders.json')
    manifest = read(EXPORT/'manifest.json')
    media_by_name = {Path(m['relative_path']).name: m for m in manifest}
    grouped = {}
    for folder in sorted((SOURCE/'Numuneler').glob('*/*')):
        if not folder.is_dir():
            continue
        code = folder.name.partition(' (')[0]
        record = grouped.setdefault(code, {'folders': [], 'media': [], 'source_ids': []})
        record['folders'].append(str(folder.resolve()))
        if not list(folder.iterdir()) and code not in by_code:
            original_ids = [int(fid) for fid, old in old_folders.items() if old['folder'] == code]
            if len(original_ids) != 1:
                raise ValueError(f'Empty folder cannot be matched uniquely: {code}')
            record['source_ids'].extend(original_ids)
        for file in folder.iterdir():
            if not file.is_file() or file.name not in media_by_name:
                raise ValueError(f'Unexpected media: {file}')
            item = media_by_name[file.name]
            with file.open('rb') as stream:
                checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
            if checksum != item['sha256']:
                raise ValueError(f'Media changed: {file}')
            fid = item['feature_id']
            record['source_ids'].append(fid)
            objects = json.loads(original[fid]['data'][item['field']][7:])
            obj = next(o for o in objects if int(o['rid']) == item['rid'])
            record['media'].append({'field': item['field'], 'object': obj, 'sha256': checksum,
                                    'size': item['size'], 'local': str(file.resolve())})
    missing = [r for r in havza if r['1. Dönem Kodu'] not in grouped]
    if any(r['2. Dönem X\n(ED50 UTM 35N)'] is not None for r in missing):
        raise ValueError('A workbook point with second-period coordinates has no sample folder')

    def payload(code, row, record, isotope=None):
        source_ids = sorted(set(record['source_ids']))
        old = original[source_ids[0]] if source_ids else None
        if row:
            created = row['Tarih Saat (TR, UTC+3)']
            if isinstance(created, datetime):
                hits = [f for f in original.values() if datetime.fromtimestamp(f['__created'],
                    timezone(timedelta(hours=3))).replace(tzinfo=None) == created]
                if len(hits) == 1:
                    old = hits[0]
            x, y = row['2. Dönem X\n(ED50 UTM 35N)'], row['2. Dönem Y\n(ED50 UTM 35N)']
            lon, lat = transform.transform(x, y)
        elif old:
            lon = old['__xmin'] / 20037508.342789244 * 180
            lat = math.degrees(2 * math.atan(math.exp(old['__ymin']/6378137)) - math.pi/2)
        else:
            raise ValueError(f'No geometry available for {code}')
        if not math.isfinite(lon) or not math.isfinite(lat) or not -180 <= lon <= 180 or not -90 < lat < 90:
            raise ValueError(f'Invalid WGS84 geometry: {code}')
        data = dict(old['data']) if old else {}
        data.update(numune_kodu=code, foto=None, video=None)
        if row:
            mapping = {'ph': 'GISCloud · pH', 't_degc': 'GISCloud · Sıcaklık (°C)',
                'ec_us_cm': 'GISCloud · EC (µS/cm)', 'do_mg_l': 'GISCloud · DO (mg/L)',
                'yass_m': 'GISCloud · YASS (m)', 'kaynak_debi_l_sn': 'GISCloud · Kaynak debisi (L/sn)',
                'time': 'Tarih Saat (TR, UTC+3)'}
            for field, header in mapping.items():
                data[field] = text(row.get(header))
            fields = [(key, text(value)) for key, value in row.items()]
            description = [f'{key.replace(chr(10), " ")}: {value}' for key, value in fields
                           if value is not None]
            data['aciklama'] = '\n'.join(description)
        if isotope:
            data['numune_adi'] = row['1. Dönem Kodu']
            data['aciklama'] += '\nİzotop kontrol kaydı: ' + json.dumps(isotope, ensure_ascii=False, default=text)
        return {'code': code, 'geometry': f'POINT({lon:.12f} {lat:.12f})', 'lon': lon, 'lat': lat,
                'data': data, 'media': record['media'], 'folders': record['folders']}

    main = [payload(code, by_code.get(code), group) for code, group in sorted(grouped.items())]
    isotope_plan = []
    for isotope in isotopes:
        code = isotope['İzotop Kodu']
        source_code = CONFIG.get('isotope_source_overrides', {}).get(code, isotope['1. Dönem Kodu'])
        record = grouped[source_code]
        if not any(f'({code})' in Path(f).name for f in record['folders']):
            raise ValueError(f'Isotope folder is not corrected: {code} / {source_code}')
        isotope_plan.append(payload(code, by_code[source_code], record, isotope))
    if len({p['code'] for p in isotope_plan}) != len(isotope_plan) or not main or not isotope_plan:
        raise ValueError('Plan must contain main and isotope points with unique codes')
    plan = {str(MAIN_LAYER): main, str(ISOTOPE_LAYER): isotope_plan}
    save(WORK/'upload_plan.json', plan)
    save(WORK/'excluded_no_folder.json', missing)
    print('Prepared:', {lid: len(items) for lid, items in plan.items()}, 'excluded:', len(missing), flush=True)


class API:
    def __init__(self):
        self.headers = {'API-Key': api_key()}
        self.request_lock = threading.Lock()
        self.last_request = 0.0

    def call(self, method, endpoint, **kwargs):
        # Source layers, source storage, and tables can never be mutated by this client.
        allowed = '|'.join(str(lid) for lid in TARGETS if lid > 0)
        if method != 'GET' and not re.fullmatch(
                rf'/layers/({allowed})/features(?:/\d+)?\.json(?:\?epsg=4326)?', endpoint):
            raise ValueError(f'Write endpoint not allowed: {endpoint}')
        for attempt in range(5):
            try:
                with self.request_lock:
                    delay = 0.8 - (time.monotonic() - self.last_request)
                    if delay > 0:
                        time.sleep(delay)
                    self.last_request = time.monotonic()
                response = requests.request(method, BASE + endpoint, headers=self.headers, timeout=120, **kwargs)
            except requests.RequestException:
                if method == 'POST' or attempt == 4:
                    raise
                time.sleep(2 ** attempt)
                continue
            if response.status_code >= 400:
                if response.status_code == 429 and attempt < 4:
                    time.sleep(max(10, int(response.headers.get('Retry-After', '10'))))
                    continue
                if method != 'POST' and response.status_code in (429,500,502,503,504) and attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f'{method} {endpoint}: HTTP {response.status_code}')
            return response.json() if response.content else None

    def features(self, lid):
        features = []
        page = 1
        while True:
            result = self.call('GET', f'/layers/{lid}/features.json', params={
                'perpage':1000, 'page':page, 'epsg':4326, 'geometry':'wkt'})
            batch = result['data']
            features.extend(batch)
            if len(features) == int(result['total']):
                break
            if not batch or len(features) > int(result['total']):
                raise ValueError('Incomplete or unstable layer response')
            page += 1
        if len({int(f['__id']) for f in features}) != len(features):
            raise ValueError('Duplicate feature IDs in paginated response')
        return features


def backup():
    validate_targets()
    if (WORK/'upload_state.json').exists():
        raise ValueError('Use a new work_dir for a new replacement; existing run state is present')
    api = API()
    for lid, map_id in TARGETS.items():
        if (WORK/f'{lid}_features_before.json').exists():
            raise FileExistsError('A backup already exists; choose a new work_dir to preserve it')
        layer = api.call('GET', f'/layers/{lid}.json')
        if int(layer['map_id']) != map_id:
            raise ValueError('Target map does not match configuration')
        columns = api.call('GET', f'/layers/{lid}/columns.json')
        features = api.features(lid)
        save(WORK/f'{lid}_layer_before.json',layer)
        save(WORK/f'{lid}_columns_before.json',columns)
        save(WORK/f'{lid}_features_before.json',{'total':len(features),'data':features,'epsg':4326})
        print('Backed up',lid,len(features),flush=True)


def preflight():
    validate_targets()
    api = API()
    plan = read(WORK/'upload_plan.json')
    for lid in TARGETS:
        before = api.features(lid)
        expected_backup = read(WORK/f'{lid}_features_before.json')['data']
        if {int(f['__id']) for f in before} != {int(f['__id']) for f in expected_backup}:
            raise ValueError('Target changed since backup')
        sample = plan[str(lid)][0]
        body = {'data':sample['data'], 'geometry':sample['geometry']}
        api.call('POST',f'/layers/{lid}/features.json?epsg=4326',json=body)
        after = api.features(lid)
        old_ids = {int(f['__id']) for f in before}
        new = [f for f in after if int(f['__id']) not in old_ids]
        if len(new) != 1:
            raise ValueError('Preflight create cannot be uniquely identified')
        feature = new[0]
        save(WORK/f'{lid}_preflight.json',feature)
        coords = re.findall(r'-?\d+(?:\.\d+)?',feature['__geometry'])
        if abs(float(coords[0])-sample['lon'])>0.00001 or abs(float(coords[1])-sample['lat'])>0.00001:
            raise ValueError('POST geometry projection does not match expected coordinates')
        if any(feature['data'].get(k)!=v for k,v in sample['data'].items()):
            raise ValueError('Preflight attributes differ')
        api.call('DELETE',f'/layers/{lid}/features/{feature["__id"]}.json')
        assert {int(f['__id']) for f in api.features(lid)} == old_ids
        print('Preflight OK',lid,flush=True)


def execute():
    validate_targets()
    api = API()
    plan = read(WORK/'upload_plan.json')
    state_path = WORK/'upload_state.json'
    state = read(state_path) if state_path.exists() else {'cleared': [], 'completed': {}}
    plan_hash = hashlib.sha256((WORK/'upload_plan.json').read_bytes()).hexdigest()
    if state_path.exists() and state.get('plan_sha256') != plan_hash:
        raise ValueError('Plan changed since this run started; restore the original plan before resuming')
    state['plan_sha256'] = plan_hash
    for lid, map_id in TARGETS.items():
        layer = api.call('GET', f'/layers/{lid}.json')
        if int(layer['id']) != lid or int(layer['map_id']) != map_id:
            raise ValueError('Target layer identity changed')
        if str(lid) not in plan or not plan[str(lid)]:
            raise ValueError('Both configured targets require a nonempty plan')
        columns = api.call('GET', f'/layers/{lid}/columns.json')
        available = {column['name'] for column in columns}
        needed = {key for item in plan[str(lid)] for key in item['data']} | {'foto','video'}
        if not needed <= available:
            raise ValueError(f'Target {lid} is missing required columns: {sorted(needed-available)}')
        # Check both backups before deleting from either layer.
        read(WORK/f'{lid}_features_before.json')
    save(state_path,state)

    for lid in TARGETS:
        lid_key = str(lid)
        expected = plan[lid_key]
        if lid not in state['cleared']:
            old = read(WORK/f'{lid}_features_before.json')['data']
            current = api.features(lid)
            original_ids = {int(f['__id']) for f in old}
            if any(int(f['__id']) not in original_ids for f in current):
                raise ValueError('Target changed since backup, refusing to clear')
            originals = {int(f['__id']): f for f in old}
            if any(feature != originals[int(feature['__id'])] for feature in current):
                raise ValueError('Target values changed since backup, refusing to clear')
            def remove(feature):
                api.call('DELETE', f'/layers/{lid}/features/{feature["__id"]}.json')
            with ThreadPoolExecutor(max_workers=2) as pool:
                for i, future in enumerate(as_completed([pool.submit(remove, f) for f in current]), 1):
                    future.result()
                    if i % 50 == 0:
                        print('Deleted', lid, i, '/', len(current), flush=True)
            if api.features(lid):
                raise ValueError('Target is not empty after clearing')
            state['cleared'].append(lid)
            save(state_path, state)
            print('Cleared', lid, flush=True)
        current = api.features(lid)
        existing = {f['data']['numune_kodu']: f for f in current}
        if len(existing) != len(current) or set(existing) - {p['code'] for p in expected}:
            raise ValueError('Unexpected/duplicate features present')
        def write_one(item):
            code = item['code']
            marker = f'{lid}:{code}'
            created = existing.get(code)
            if created is None:
                api.call('POST', f'/layers/{lid}/features.json?epsg=4326',
                         json={'data':item['data'], 'geometry':item['geometry']})
                # Reconcile by the unique final code, including when the API returns an empty create body.
                escaped = code.replace("'", "''")
                response = api.call('GET', f'/layers/{lid}/features.json', params={
                    'where': f"numune_kodu='{escaped}'", 'epsg':4326, 'geometry':'wkt', 'perpage':1000})
                matching = response['data']
                if len(matching) != 1:
                    raise ValueError(f'Creation not uniquely reconciled: {code}')
                created = matching[0]
            fid = int(created['__id'])
            coords = re.findall(r'-?\d+(?:\.\d+)?', created['__geometry'])
            if abs(float(coords[0])-item['lon']) > 0.00001 or abs(float(coords[1])-item['lat']) > 0.00001:
                raise ValueError(f'Created geometry differs: {lid}/{fid}')
            data = dict(item['data'])
            for field in ('foto', 'video'):
                objects = []
                for media in item['media']:
                    if media['field'] == field:
                        obj = dict(media['object'])
                        obj.update(lid=str(lid),fid=str(fid),field=field)
                        objects.append(obj)
                data[field] = '___json'+json.dumps(objects,ensure_ascii=False,separators=(',',':')) if objects else None
            if all(created['data'].get(k) == v for k,v in data.items()):
                return marker, fid
            api.call('PUT', f'/layers/{lid}/features/{fid}.json',json={'data':data})
            checked = api.call('GET', f'/layers/{lid}/features/{fid}.json')
            if any(checked['data'].get(k) != v for k,v in data.items()):
                raise ValueError(f'Feature values failed verification: {code}')
            return marker, fid
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write_one, item) for item in expected]
            for i, future in enumerate(as_completed(futures), 1):
                marker, fid = future.result()
                state['completed'][marker] = fid
                save(state_path, state)
                if i % 20 == 0 or i == len(expected):
                    print('Uploaded', lid, i, '/', len(expected), flush=True)
        final = api.features(lid)
        assert len(final) == len(expected)
        assert {f['data']['numune_kodu'] for f in final} == {p['code'] for p in expected}
        save(WORK/f'{lid}_features_after.json', final)
    print('Both target layers completed.', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['prepare','backup','preflight','execute'])
    parser.add_argument('--confirm-replace', action='store_true',
                        help='Allow writing to targets, including deletion of existing points')
    args = parser.parse_args()
    if args.mode in ('execute','preflight') and not args.confirm_replace:
        parser.error('Writing requires --confirm-replace; run prepare and backup first')
    {'prepare':prepare,'backup':backup,'preflight':preflight,'execute':execute}[args.mode]()
