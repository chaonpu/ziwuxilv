"""Regression for BSE annual Equity notice 20261222-8 (2027)."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import calendar_adapters as a
import calendar_sync as s
import calendar_runtime as runtime
from calendar_pdf import bse_notice_id

FIX=Path(__file__).with_name('fixtures')/'bse-2027-official-notice.json'
URL='https://www.bseindia.com/downloads/UploadDocs/Notices/20261222-8/20261222-8.pdf'
EXPECTED={'2027-01-26','2027-03-10','2027-03-22','2027-03-26','2027-04-14','2027-04-15','2027-04-19','2027-05-17','2027-06-16'}

class BseNoticeTests(unittest.TestCase):
    def test_notice_exact_dates_and_special(self):
        record=a.parse_bse_notice(FIX.read_text())['2027']
        self.assertEqual(EXPECTED,set(record['holidays']))
        self.assertEqual(['2027-10-29'],record['unknownDates'])
        self.assertEqual({},record['overrides'])
        self.assertEqual(('2027-01-01','2027-12-31'),(record['coverageStart'],record['coverageEnd']))
        self.assertIsNotNone(bse_notice_id(URL))
        self.assertIsNone(bse_notice_id(URL.replace('/20261222-8.pdf','/20261222-9.pdf')))
        self.assertIsNone(bse_notice_id(URL.replace('www.bseindia.com','evil.example')))
        self.assertIn(URL,s.SOURCES['IN_EQ']['urls'])

    def test_truncated_or_wrong_scope_and_missing_muhurat_fail_closed(self):
        original=json.loads(FIX.read_text())
        mutations=[
            lambda x:x['tables'][0].pop(5),
            lambda x:x['tables'][0].pop(),
            lambda x:x['tables'][1].pop(5),
            lambda x:x['tables'][1].pop(),
            lambda x:x['tables'][1][1].__setitem__(3,'Monday'),
            lambda x:x['tables'][0][1].__setitem__(2,'26-Jan-26'),
            lambda x:x['tables'][0][-1].__setitem__(1,'Diwali Laxmi Pujan'),
            lambda x:x.__setitem__('text',x['text'].split('*Muhurat')[0]+' Following Holidays are Falling on Saturday / Sunday'),
            lambda x:x.__setitem__('text',x['text'].replace('October 29','October 28')),
            lambda x:x.__setitem__('text',x['text'].replace('Equity and Equity Derivatives Segments','Currency Segments')),
            lambda x:x.__setitem__('year','2028'),
        ]
        for mutate in mutations:
            facts=deepcopy(original);mutate(facts)
            with self.subTest(facts=facts):
                with self.assertRaises(ValueError):a.parse_bse_notice(json.dumps(facts))

    def test_registered_cloud_sync_adds_only_future_bse_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            shutil.copytree(s.ROOT/'calendars',root/'calendars')
            index=json.loads((root/'calendars/current.json').read_bytes())
            data=runtime.validate((root/index['path']).read_bytes())['data']
            # Reset the fixture to the pre-repair state even after production
            # publishes the new year, so the daily test remains repeatable.
            data['calendars']['IN_EQ']['years'].pop('2027',None)
            raw=runtime.canonical(data);before=runtime.validate(raw)
            path='calendars/releases/'+before['revision']+'.json'
            (root/path).write_bytes(raw)
            (root/'calendars/current.json').write_bytes(runtime.canonical({'schemaVersion':1,'sha256':before['revision'],'path':path}))
            # Avoid network in CI; the actual PDF extraction is tested separately
            # from this end-to-end normalized-facts publication test.
            spec=deepcopy(s.SOURCES['IN_EQ'])
            spec['urls']=[URL];spec.pop('discoveryUrls',None)
            def only_bse(cal,policy,now,force,**kw):
                return (True,'test') if kw.get('adapter')=='bse-equities-annual' else (False,'test')
            original_source_text=s.source_text
            def normalized(raw,url=None):
                return raw.decode() if url==URL else original_source_text(raw,url)
            with patch.object(s,'SOURCES',{**s.SOURCES,'IN_EQ':spec}),patch.object(s,'should_check',only_bse),patch.object(s,'source_text',normalized):
                result=s.sync(root,now=datetime(2026,12,23,16,tzinfo=ZoneInfo('Asia/Shanghai')),force=True,fetch=lambda u:FIX.read_bytes())
            index=json.loads((root/'calendars/current.json').read_bytes())
            after=runtime.validate((root/index['path']).read_bytes())
            self.assertEqual(['IN_EQ:2027'],result['changedCalendars'])
            expected=deepcopy(before['data'])
            record=after['data']['calendars']['IN_EQ']['years']['2027']
            self.assertEqual(EXPECTED,set(record['holidays']))
            self.assertEqual(['2027-10-29'],record['unknownDates'])
            self.assertEqual([URL],record['sources'])
            expected['calendars']['IN_EQ']['years']['2027']=record
            self.assertEqual(expected,after['data'])

if __name__=='__main__':unittest.main()
