"""A50 reference feeds are bounded, disclosed and preserve historical dates."""
from copy import deepcopy
from datetime import date,datetime,timedelta
from html import escape
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import calendar_a50 as a
import calendar_sync as s
import calendar_runtime as r
import calendar_ops as ops
import calendar_watchdog as watch
from calendar_adapters import a50_unknown_provider_calendar

NOW=datetime(2026,10,23,22,tzinfo=ZoneInfo('Asia/Shanghai'))
FACTS=json.loads((Path(__file__).with_name('fixtures')/'a50-forex-reference-20261023.json').read_text())
IDENTITY='富时中国A50期货CFD <script>futures_app.code="CHA50CFD";</script>'
SPEC='\n'.join(FACTS['contractRows'])


def html(row=None,header=None):
    rows=[header or FACTS['header'],row or FACTS['row']]
    return '交易时间和节假日安排 即将到来的节假日 下表所示时间均为北京时间(GMT+8):<table>'+''.join(
        '<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in row)+'</tr>' for row in rows)+'</table>© FOREX.COM 2026'


SG_URL='https://www.forex.com/en-sg/help-and-support/market-trading-hours/'
SG_HEADER=['Name','Wed 16 Dec','Thu 24 Dec','Fri 25 Dec','Mon 28 Dec','Wed 30 Dec','Thu 31 Dec']
SG_ROW=['China A50','normal hours','normal hours','NO TRADING','normal hours','normal hours','normal hours']
SG_NOW=datetime(2026,11,30,18,tzinfo=ZoneInfo('Asia/Shanghai'))


def sg_html(row=None,header=None):
    return ('Market hours and holidays Upcoming Holidays All times listed are SGT.'
            +'<table>'+''.join('<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in r)+'</tr>'
                                for r in (header or SG_HEADER,row or SG_ROW))+'</table> © FOREX.COM 2026')


def baseline():
    data=r.validate(r.seed_path().read_bytes())['data']
    cal=data['calendars']['A50_CFD'];cal['years'].update(a50_unknown_provider_calendar(cal,IDENTITY,'2026-10-24'))
    return r.validate(r.canonical(data))


class A50ReferenceTests(unittest.TestCase):
    def test_reviewed_public_rows_publish_only_future_on_both_holiday_transport_failures(self):
        # Replay the original November proof independently of the current pointer.
        spec={**s.SOURCES['A50_CFD'],'reviewedHolidaySha256':'bee2996275a7f4c1632afad1dee62de9fd9277d2f6d766ab64f2ffbef8792bfe'}
        digest=spec['reviewedHolidaySha256']
        evidence=(Path(__file__).resolve().parents[1]/'calendars/a50-reviewed'/(digest+'.json')).read_bytes()
        sources={spec['urls'][0]:IDENTITY,spec['urls'][2]:SPEC}
        with tempfile.TemporaryDirectory() as td,patch.dict(s.SOURCES,{'A50_CFD':spec},clear=True):
            root=Path(td);before=baseline();rev=before['revision']
            (root/'calendars/releases').mkdir(parents=True);path='calendars/releases/'+rev+'.json'
            (root/path).write_bytes(r.canonical(before['data']))
            (root/'calendars/current.json').write_bytes(r.canonical({'schemaVersion':1,'sha256':rev,'path':path}))
            folder=root/'calendars/a50-reviewed';folder.mkdir()
            proof_path=folder/(digest+'.json');proof_path.write_bytes(evidence)
            def fetch(url):
                if url not in sources:raise OSError('holiday source unavailable')
                return sources[url].encode()
            result=s.sync(root,force=True,now=SG_NOW,fetch=fetch)
            self.assertEqual(['A50_CFD:2026'],result['changedCalendars'])
            state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual('reviewed_third_party_cfd_reference',state['sourceMode'])
            self.assertEqual(digest,state['reviewedHolidayReference']['evidenceSha256'])
            self.assertNotIn('lastSourceSuccessAt',state)
            self.assertFalse((root/'calendars/a50-reference-cache/current.json').exists())
            self.assertEqual('2026-12-31',state['referenceValidThrough'])
            active=ops.snapshot(root)[1]
            self.assertEqual(0,ops.impact(before,active,SG_NOW.date())['historicalChangedDays'])
            for day,kind in (('2026-11-30','UNKNOWN'),('2026-12-01','NORMAL'),
                             ('2026-12-25','UNKNOWN'),('2026-12-31','NORMAL'),('2027-01-01','UNKNOWN')):
                self.assertEqual(kind,r.day_rule(active,'A50_CFD',day)['kind'])
            record=active['data']['calendars']['A50_CFD']['years']['2026']
            self.assertEqual(['2026-12-25'],record['reference']['closedWeekdays'])
            self.assertFalse(record['reference']['providerScheduleVerified'])
            def load(now=SG_NOW,identity=IDENTITY,contracts=SPEC):
                return a.load_reviewed_reference(root,digest,identity,contracts,spec['urls'],SG_URL,now)
            with self.assertRaises(ValueError):load(now=SG_NOW+timedelta(days=8))
            with self.assertRaises(ValueError):load(identity=IDENTITY.replace('CHA50CFD','MCA'))
            with self.assertRaises(ValueError):load(contracts=SPEC.replace('05:15','04:00',1))
            proof_path.write_bytes(evidence+b' ')
            with self.assertRaises(ValueError):load()
            proof_path.write_bytes(evidence)
            sources[spec['urls'][1]]='reachable changed format'
            held=s.sync(root,force=True,now=SG_NOW,fetch=fetch)
            self.assertEqual('held_preserving_active_calendar',held['results']['A50_CFD'])
            self.assertEqual(result['activeRevision'],held['activeRevision'])


    def test_december_sgt_aedt_review_cannot_authorize_new_year_sina_session(self):
        root=Path(__file__).resolve().parents[1]
        digest='1b0aac08f402472b8017addf23b1d84a0b3568a0f0a8384099530eef3a450e8b'
        spec=s.SOURCES['A50_CFD']
        now=datetime(2026,12,25,12,tzinfo=ZoneInfo('Asia/Shanghai'))
        def read(at):
            return a.load_reviewed_reference(root,digest,IDENTITY,SPEC,spec['urls'],SG_URL,at)
        ref,proof=read(now)
        self.assertEqual('2026-12-26',ref['start'])
        self.assertEqual('2027-01-26',ref['end'])
        self.assertEqual('CLOSED',ref['exceptions']['2027-01-01'])
        self.assertFalse(ref['providerScheduleVerified'])
        self.assertEqual(7,proof['maximumReuseDays'])
        yrs=a.apply_reference(baseline()['data']['calendars']['A50_CFD'],ref,now.date())
        self.assertIn('2027-01-01',yrs['2027']['unknownDates'])
        self.assertNotIn('2027-01-01',yrs['2027']['holidays'])
        with self.assertRaisesRegex(ValueError,'a50_review_expired'):read(now+timedelta(days=8))

    def test_australia_alternative_uses_only_categorical_holiday_states(self):
        body=sg_html().replace('Market hours and holidays Upcoming Holidays All times listed are SGT.',
            'FOREX.com trading hours Market holidays All times listed below are AEST:')
        ref=a.reference_schedule(IDENTITY,a.normalize_au_holiday_html(body,SG_NOW.date()),SPEC,SG_NOW.date())
        self.assertEqual('CLOSED',ref['exceptions']['2026-12-25'])
        self.assertEqual('2026-12-31',ref['end'])
        self.assertEqual(['09:00-16:30','17:00-05:15+1'],ref['regularSessions'])
        summer=a.normalize_au_holiday_html(body.replace('AEST','AEDT'),SG_NOW.date())
        self.assertEqual(ref,a.reference_schedule(IDENTITY,summer,SPEC,SG_NOW.date()))
        with self.assertRaises(ValueError):a.normalize_au_holiday_html(body.replace('AEST','SGT'),SG_NOW.date())
        partial=body.replace('NO TRADING','CLOSE 12.30PM')
        ref=a.reference_schedule(IDENTITY,a.normalize_au_holiday_html(partial,SG_NOW.date()),SPEC,SG_NOW.date())
        self.assertEqual('UNKNOWN',ref['exceptions']['2026-12-25'])

    def test_canada_fallback_preserves_reference_scope_and_never_imports_et_clocks(self):
        ca_url='https://www.forex.com/en-ca/help-and-support/market-trading-hours/'
        spec=s.SOURCES['A50_CFD']
        self.assertIn(ca_url,spec['holidayAdditionalUrls'])
        body=sg_html().replace('Upcoming Holidays All times listed are SGT.',
                                'All times listed below are ET:')
        normalized=a.normalize_ca_holiday_html(body,SG_NOW.date())
        ref=a.reference_schedule(IDENTITY,normalized,SPEC,SG_NOW.date())
        self.assertEqual('CLOSED',ref['exceptions']['2026-12-25'])
        self.assertEqual('2026-12-31',ref['end'])
        self.assertEqual(['09:00-16:30','17:00-05:15+1'],ref['regularSessions'])
        partial=body.replace('NO TRADING','CLOSE 1PM')
        ref=a.reference_schedule(IDENTITY,a.normalize_ca_holiday_html(partial,SG_NOW.date()),SPEC,SG_NOW.date())
        self.assertEqual('UNKNOWN',ref['exceptions']['2026-12-25'])
        for invalid in (body.replace(' ET:', ' GMT:'),body.replace('China A50','MSCI China A50 Connect')):
            with self.assertRaises(ValueError):a.normalize_ca_holiday_html(invalid,SG_NOW.date())
        sources={spec['urls'][0]:IDENTITY,spec['urls'][2]:SPEC,ca_url:body}
        with tempfile.TemporaryDirectory() as td,patch.dict(s.SOURCES,{'A50_CFD':spec},clear=True):
            root=Path(td);before=baseline();rev=before['revision']
            (root/'calendars/releases').mkdir(parents=True);path='calendars/releases/'+rev+'.json'
            (root/path).write_bytes(r.canonical(before['data']))
            (root/'calendars/current.json').write_bytes(r.canonical({'schemaVersion':1,'sha256':rev,'path':path}))
            def fetch(url):
                if url not in sources:raise OSError('other region unavailable')
                return sources[url].encode()
            result=s.sync(root,force=True,now=SG_NOW,fetch=fetch)
            self.assertEqual(['A50_CFD:2026'],result['changedCalendars'])
            state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual(ca_url,state['referenceSourceUrl'])
            self.assertFalse(state['providerScheduleVerified'])
            self.assertEqual(SG_NOW.isoformat(timespec='seconds'),state['lastSourceSuccessAt'])
            self.assertEqual(0,ops.impact(before,ops.snapshot(root)[1],SG_NOW.date())['historicalChangedDays'])

    def test_singapore_holiday_table_keeps_product_clock_and_window(self):
        normalized=a.normalize_sg_holiday_html(sg_html(),SG_NOW.date())
        ref=a.reference_schedule(IDENTITY,normalized,SPEC,SG_NOW.date())
        self.assertEqual(('2026-12-01','2026-12-31'),(ref['start'],ref['end']))
        self.assertEqual('CLOSED',ref['exceptions']['2026-12-25'])
        self.assertEqual('NORMAL',ref['exceptions']['2026-12-24'])
        self.assertEqual(['09:00-16:30','17:00-05:15+1'],ref['regularSessions'])
        for body in (sg_html(row=['MSCI China A50 Connect']+SG_ROW[1:]),
                     sg_html(header=['Name','Mon 16 Dec']+SG_HEADER[2:]),
                     sg_html().replace('SGT','GMT'),
                     sg_html().replace('2026','2025')):
            with self.assertRaises(ValueError):a.normalize_sg_holiday_html(body,SG_NOW.date())
        partial=SG_ROW.copy();partial[2]='CLOSE 12.30PM'
        ref=a.reference_schedule(IDENTITY,a.normalize_sg_holiday_html(sg_html(partial),SG_NOW.date()),SPEC,SG_NOW.date())
        self.assertEqual('UNKNOWN',ref['exceptions']['2026-12-24'])

    def test_singapore_fallback_publishes_and_caches_real_source_identity(self):
        spec=s.SOURCES['A50_CFD'];self.assertEqual(SG_URL,spec['holidayAlternativeUrl'])
        sources={spec['urls'][0]:IDENTITY,spec['urls'][2]:SPEC,SG_URL:sg_html()}
        with tempfile.TemporaryDirectory() as td,patch.dict(s.SOURCES,{'A50_CFD':spec},clear=True):
            root=Path(td);before=baseline();rev=before['revision']
            (root/'calendars/releases').mkdir(parents=True);path='calendars/releases/'+rev+'.json'
            (root/path).write_bytes(r.canonical(before['data']))
            (root/'calendars/current.json').write_bytes(r.canonical({'schemaVersion':1,'sha256':rev,'path':path}))
            def fetch(url):
                if url not in sources:raise OSError('primary unavailable')
                return sources[url].encode()
            result=s.sync(root,force=True,now=SG_NOW,fetch=fetch)
            self.assertEqual(['A50_CFD:2026'],result['changedCalendars'])
            state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual(SG_URL,state['referenceSourceUrl'])
            self.assertEqual('2026-12-31',state['referenceValidThrough'])
            active=ops.snapshot(root)[1]
            self.assertEqual(0,ops.impact(before,active,SG_NOW.date())['historicalChangedDays'])
            for day,kind in (('2026-11-30','UNKNOWN'),('2026-12-01','NORMAL'),
                             ('2026-12-25','UNKNOWN'),('2026-12-31','NORMAL'),('2027-01-01','UNKNOWN')):
                self.assertEqual(kind,r.day_rule(active,'A50_CFD',day)['kind'])
            del sources[SG_URL]
            s.sync(root,force=True,now=SG_NOW+timedelta(days=1),fetch=fetch)
            cache_state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual(SG_URL,cache_state['referenceCache']['holidaySourceUrl'])
            self.assertEqual('2026-12-31',cache_state['referenceValidThrough'])

    def test_cache_is_bounded_and_cannot_extend_original_window(self):
        import hashlib
        hashes=[hashlib.sha256(x.encode()).hexdigest() for x in (IDENTITY,html(),SPEC)]
        urls=s.SOURCES['A50_CFD']['urls']
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);digest=a.save_reference_cache(root,IDENTITY,html(),SPEC,hashes,urls,NOW)
            ref,proof=a.load_reference_cache(root,IDENTITY,SPEC,hashes[2],urls,NOW+timedelta(days=2))
            self.assertEqual(('2026-10-26','2026-11-27'),(ref['start'],ref['end']))
            self.assertEqual(digest,proof['cacheSha256']);self.assertEqual(NOW.isoformat(timespec='seconds'),proof['sourceCheckedAt'])
            with self.assertRaises(ValueError):a.load_reference_cache(root,IDENTITY,SPEC,hashes[2],urls,NOW+timedelta(days=8))
            with self.assertRaises(ValueError):a.load_reference_cache(root,IDENTITY,SPEC,hashes[2],urls,NOW-timedelta(seconds=1))

    def test_cache_rejects_tampering_changed_contract_and_wrong_product(self):
        import hashlib
        hashes=[hashlib.sha256(x.encode()).hexdigest() for x in (IDENTITY,html(),SPEC)]
        urls=s.SOURCES['A50_CFD']['urls']
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);digest=a.save_reference_cache(root,IDENTITY,html(),SPEC,hashes,urls,NOW)
            for identity,contract in ((IDENTITY,'0'*64),(IDENTITY.replace('CHA50CFD','MCA'),hashes[2])):
                with self.assertRaises(ValueError):a.load_reference_cache(root,identity,SPEC,contract,urls,NOW)
            p=root/'calendars/a50-reference-cache'/(digest+'.json');p.write_bytes(p.read_bytes()+b' ')
            with self.assertRaises(ValueError):a.load_reference_cache(root,IDENTITY,SPEC,hashes[2],urls,NOW)

    def test_actual_broker_rows_resolve_only_published_rolling_window(self):
        ref=a.reference_schedule(IDENTITY,html(),SPEC,NOW.date())
        self.assertEqual(('2026-10-24','2026-11-27'),(ref['start'],ref['end']))
        self.assertEqual('third_party_reference',ref['evidenceLevel']);self.assertFalse(ref['providerScheduleVerified'])
        self.assertEqual(12,len(ref['exceptions']));self.assertEqual({'NORMAL'},set(ref['exceptions'].values()))

    def test_wrong_sina_product_wrong_weekly_spec_and_wrong_index_rejected(self):
        for identity,body,spec in ((IDENTITY.replace('CHA50CFD','MCA'),html(),SPEC),
                (IDENTITY,html(),SPEC.replace('05:15','04:00',1)),
                (IDENTITY,html([c.replace('中国A50指数','明晟中国A50互联互通指数') for c in FACTS['row']]),SPEC)):
            with self.assertRaises(ValueError):a.reference_schedule(identity,body,spec,NOW.date())

    def test_stale_year_date_order_and_truncated_table_rejected(self):
        for body,today in ((html(),date(2026,12,1)),(html(),date(2027,10,23)),
                (html(header=[FACTS['header'][0]]+list(reversed(FACTS['header'][1:]))),NOW.date()),
                (html(row=FACTS['row'][:-1]),NOW.date())):
            with self.assertRaises(ValueError):a.reference_schedule(IDENTITY,body,SPEC,today)

    def test_multiple_conflicting_product_tables_are_not_merged(self):
        row=list(FACTS['row']);row[-1]='休市'
        with self.assertRaises(ValueError):a.reference_schedule(IDENTITY,html()+html(row),SPEC,NOW.date())

    def test_closed_and_partial_day_status_do_not_become_normal(self):
        row=list(FACTS['row']);row[1]='休市';row[2]='关市 2AM ND'
        ref=a.reference_schedule(IDENTITY,html(row),SPEC,NOW.date())
        self.assertEqual('CLOSED',ref['exceptions']['2026-10-26'])
        self.assertEqual('UNKNOWN',ref['exceptions']['2026-10-30'])
        record=a.apply_reference(baseline()['data']['calendars']['A50_CFD'],ref,NOW.date())['2026']
        self.assertEqual(['2026-10-26'],record['reference']['closedWeekdays'])
        for day in ('2026-10-26','2026-10-30'):
            self.assertIn(day,record['unknownDates'])
            self.assertNotIn(day,record['overrides'])
            self.assertNotIn(day,record['holidays'])

    def test_only_a50_future_dates_change_and_other_years_stay_unknown(self):
        before=baseline();data=deepcopy(before['data']);ref=a.reference_schedule(IDENTITY,html(),SPEC,NOW.date())
        data['calendars']['A50_CFD']['years'].update(a.apply_reference(data['calendars']['A50_CFD'],ref,NOW.date()))
        after=r.validate(r.canonical(data));report=ops.impact(before,after,NOW.date())
        self.assertEqual({'A50_CFD':35},report['byCalendar']);self.assertEqual(0,report['historicalChangedDays'])
        self.assertEqual('CLOSED',r.day_rule(after,'A50_CFD','2026-10-24')['kind'])
        self.assertEqual('NORMAL',r.day_rule(after,'A50_CFD','2026-10-26')['kind'])
        self.assertEqual('NORMAL',r.day_rule(after,'A50_CFD','2026-11-27')['kind'])
        for day in ('2026-11-28','2027-01-04','2028-01-03'):
            self.assertEqual('UNKNOWN',r.day_rule(after,'A50_CFD',day)['kind'])

    def test_shorter_new_window_retracts_previously_known_future_reference_days(self):
        before=baseline()['data']['calendars']['A50_CFD'];ref=a.reference_schedule(IDENTITY,html(),SPEC,NOW.date())
        before['years'].update(a.apply_reference(before,ref,NOW.date()))
        ref=deepcopy(ref);ref['end']='2026-11-20'
        record=a.apply_reference(before,ref,NOW.date())['2026']
        self.assertIn('2026-11-27',record['unknownDates']);self.assertNotIn('2026-11-27',record['overrides'])
        self.assertIn('2026-11-20',record['overrides'])

    def test_window_cannot_be_expanded_by_input_or_change_the_current_day(self):
        ref=a.reference_schedule(IDENTITY,html(),SPEC,NOW.date());ref['start']='2026-10-23'
        with self.assertRaises(ValueError):a.apply_reference(baseline()['data']['calendars']['A50_CFD'],ref,NOW.date())
        ref['start']='2026-10-24';ref['end']='2027-01-31'
        with self.assertRaises(ValueError):a.apply_reference(baseline()['data']['calendars']['A50_CFD'],ref,NOW.date())

    def test_reference_is_daily_outside_q4_and_monitor_uses_effective_end(self):
        cal=baseline()['data']['calendars']['A50_CFD'];now=NOW.replace(month=7)
        state={'adapter':'a50-cfd-reference','lastAttemptAt':now.isoformat(),'parsedYears':['2026']}
        self.assertEqual((True,'rolling_reference_daily'),s.should_check(cal,state,now+timedelta(days=1),adapter='a50-cfd-reference'))
        snap=baseline();ref=a.reference_schedule(IDENTITY,html(),SPEC,NOW.date())
        snap['data']['calendars']['A50_CFD']['years'].update(a.apply_reference(cal,ref,NOW.date()))
        snap=r.validate(r.canonical(snap['data']))
        health={'schemaVersion':1,'activeRevision':snap['revision'],'calendars':{k:{'lastAttemptAt':NOW.isoformat(),'adapter':'test'} for k in snap['data']['calendars']}}
        health['calendars']['A50_CFD']['adapter']='a50-cfd-reference'
        report=watch.assess(snap,health,[],NOW)
        item=next(i for i in report['calendars'] if i['calendarId']=='A50_CFD')
        self.assertEqual(35,item['coverageDaysRemaining']);self.assertEqual(48,item['limitHours'])
        warning=next(w for w in ops.coverage(snap,NOW.date()) if w['calendarId']=='A50_CFD')
        self.assertEqual('rolling_reference_window_ending',warning['reason'])

    def test_real_sync_publishes_disclosed_reference_and_failure_preserves_bytes(self):
        spec=s.SOURCES['A50_CFD'];sources=dict(zip(spec['urls'],(IDENTITY,html(),SPEC)))
        with tempfile.TemporaryDirectory() as td,patch.dict(s.SOURCES,{'A50_CFD':spec},clear=True):
            root=Path(td);before=baseline();raw=r.canonical(before['data']);rev=before['revision']
            (root/'calendars/releases').mkdir(parents=True);path='calendars/releases/'+rev+'.json'
            (root/path).write_bytes(raw);(root/'calendars/current.json').write_bytes(r.canonical({'schemaVersion':1,'sha256':rev,'path':path}))
            def fetch(url):
                if url not in sources:raise OSError('other market unavailable in isolated test')
                return sources[url].encode()
            result=s.sync(root,force=True,now=NOW,fetch=fetch)
            self.assertEqual(['A50_CFD:2026'],result['changedCalendars'])
            state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual('published_third_party_reference',state['status']);self.assertFalse(state['providerScheduleVerified'])
            self.assertEqual('2026-11-27',state['referenceValidThrough'])
            active=ops.snapshot(root)[1];self.assertEqual(0,ops.impact(before,active,NOW.date())['historicalChangedDays'])
            def holiday_offline(url):
                if url==spec['urls'][1]:raise OSError('holiday site unavailable')
                return fetch(url)
            cached=s.sync(root,force=True,now=NOW+timedelta(days=1),fetch=holiday_offline)
            cache_state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual('verified_third_party_reference',cached['results']['A50_CFD'])
            self.assertTrue(cache_state['recoverableSourceFailure'])
            self.assertEqual(NOW.isoformat(timespec='seconds'),cache_state['referenceCache']['sourceCheckedAt'])
            self.assertEqual('2026-11-27',cache_state['referenceValidThrough'])
            self.assertEqual(NOW.isoformat(timespec='seconds'),cache_state['lastSourceSuccessAt'])
            def offline(url):raise OSError('network unavailable')
            again=s.sync(root,force=True,now=NOW+timedelta(days=1),fetch=offline)
            self.assertEqual(result['activeRevision'],again['activeRevision'])
            self.assertEqual('held_preserving_active_calendar',again['results']['A50_CFD'])
            held=json.loads((root/'calendars/health.json').read_bytes())['calendars']['A50_CFD']
            self.assertEqual('2026-11-27',held['referenceValidThrough'])


if __name__=='__main__':unittest.main()
