"""Regression tests for failures that could affect destructive or resumed transfers."""
import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import export_giscloud_readonly as download
import replace_giscloud_v3 as upload


class TransferTests(unittest.TestCase):
    def api(self):
        with patch.object(upload, 'api_key', return_value='test-only'):
            return upload.API()

    def test_source_and_non_feature_writes_never_reach_http(self):
        api = self.api()
        with patch.object(upload, 'TARGETS', {20: 2, 30: 3}), patch.object(upload.requests, 'request') as request:
            for endpoint in ['/layers/10/features.json','/layers/20.json',
                             '/layers/20/features_bad.json','/tables/example/rows']:
                with self.assertRaises(ValueError):
                    api.call('DELETE', endpoint)
            request.assert_not_called()

    def test_rate_limited_post_waits_and_retries(self):
        api = self.api()
        rejected = Mock(status_code=429,headers={'Retry-After':'12'})
        accepted = Mock(status_code=201,content=b'{}')
        accepted.json.return_value = {'id': 1}
        with patch.object(upload, 'TARGETS', {20:2,30:3}), patch.object(
                upload.requests, 'request', side_effect=[rejected,accepted]) as request, patch.object(upload.time,'sleep') as sleep:
            self.assertEqual(api.call('POST','/layers/20/features.json',json={}), {'id':1})
            self.assertEqual(request.call_count,2)
            self.assertIn(unittest.mock.call(12),sleep.call_args_list)

    def test_feature_pagination_includes_all_pages(self):
        api = self.api()
        with patch.object(api,'call',side_effect=[
                {'total':3,'data':[{'__id':1},{'__id':2}]},
                {'total':3,'data':[{'__id':3}]}]):
            self.assertEqual([f['__id'] for f in api.features(20)],[1,2,3])

    def test_empty_layer_exports_valid_empty_snapshot(self):
        class Response:
            def __init__(self, body):
                self.body = body
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return self.body
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
                download, MAP_ID=1,LAYER_ID=2,OUT=Path(folder)), patch.object(download,'get',side_effect=[
                    Response(b'{"map_id":1}'),Response(b'{"total":0,"data":[]}')]):
            self.assertEqual(download.snapshot('test-only'),[])

    def test_download_failure_returns_error_without_losing_exception(self):
        entry = {'relative_path':'owner/code/file.jpg','source_path':'/example/file.jpg'}
        with tempfile.TemporaryDirectory() as folder, patch.object(download,'MEDIA_ROOT',Path(folder)), patch.object(
                download,'get',side_effect=HTTPError('https://api.giscloud.com/1/example',404,'missing',{},None)):
            result = download.download_one(entry,'test-only')
            self.assertIn('404',result['error'])

    def test_folder_suffixes_do_not_merge_distinct_records(self):
        items = [{'__id':i,'__owner':10,'data':{'numune_kodu':'A'}} for i in (3,1,2)]
        self.assertEqual(download.folder_map(items),{1:('10','A'),2:('10','A_2'),3:('10','A_3')})

    def test_missing_second_backup_prevents_all_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            plan = {str(lid):[{'data':{'numune_kodu':'sample'}}] for lid in [20,30]}
            (work/'upload_plan.json').write_text(json.dumps(plan),encoding='utf-8')
            (work/'20_features_before.json').write_text('{"data":[]}',encoding='utf-8')
            api = Mock()
            def response(method, endpoint):
                self.assertEqual(method,'GET')
                if endpoint.endswith('/columns.json'):
                    return [{'name':name} for name in ['numune_kodu','foto','video']]
                lid = int(endpoint.split('/')[2].split('.')[0])
                return {'id':lid,'map_id':{20:2,30:3}[lid]}
            api.call.side_effect = response
            with patch.multiple(upload,WORK=work,TARGETS={20:2,30:3}), patch.object(
                    upload,'validate_targets'), patch.object(upload,'API',return_value=api):
                with self.assertRaises(FileNotFoundError):
                    upload.execute()
            api.features.assert_not_called()


if __name__ == '__main__':
    unittest.main()
