"""Read-only comparison of uploaded points against the prepared plan."""
from collections import Counter
import argparse
import hashlib
import json
import re

import requests

from replace_giscloud_v3 import API, WORK, BASE, read, save
from settings import validate_targets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-media', action='store_true',
                        help='Download one photo and one video per layer and compare SHA-256')
    args = parser.parse_args()
    validate_targets()
    api = API()
    plan = read(WORK/'upload_plan.json')
    report = {}
    for lid_text, items in plan.items():
        actual = api.features(int(lid_text))
        by_code = {feature['data']['numune_kodu']: feature for feature in actual}
        if len(actual) != len(items) or len(by_code) != len(actual):
            raise ValueError(f'Point count or unique codes failed: {lid_text}')
        counts = Counter()
        media_checks = []
        checked_types = set()
        for item in items:
            feature = by_code[item['code']]
            expected = dict(item['data'])
            for field in ('foto','video'):
                objects = []
                for media in item['media']:
                    if media['field'] != field:
                        continue
                    obj = dict(media['object'])
                    obj.update(lid=lid_text, fid=str(feature['__id']), field=field)
                    objects.append(obj)
                    if args.check_media and field not in checked_types:
                        endpoint = (f"{BASE}/layers/{lid_text}/features/{feature['__id']}/"
                                    f"{field}/resources/{obj['rid']}")
                        with requests.get(endpoint,headers=api.headers,stream=True,timeout=180) as response:
                            response.raise_for_status()
                            digest = hashlib.sha256()
                            size = 0
                            for chunk in response.iter_content(1024*1024):
                                size += len(chunk)
                                digest.update(chunk)
                        if size != media['size'] or digest.hexdigest() != media['sha256']:
                            raise ValueError(f'Remote media differs: {lid_text}/{item["code"]}')
                        checked_types.add(field)
                        media_checks.append({'code':item['code'],'field':field,'sha256_verified':True})
                expected[field] = ('___json'+json.dumps(objects,ensure_ascii=False,separators=(',',':'))
                                   if objects else None)
                counts[field] += len(objects)
            if any(feature['data'].get(key) != value for key,value in expected.items()):
                raise ValueError(f'Attribute or attachment discrepancy: {lid_text}/{item["code"]}')
            coordinates = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?',feature['__geometry'])]
            if abs(coordinates[0]-item['lon']) > 0.00001 or abs(coordinates[1]-item['lat']) > 0.00001:
                raise ValueError(f'Geometry discrepancy: {lid_text}/{item["code"]}')
        report[lid_text] = {'points':len(actual),'photos':counts['foto'],'videos':counts['video'],
                            'all_values_verified':True,'media_checks':media_checks}
    save(WORK/'verification_report.json',report)
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
