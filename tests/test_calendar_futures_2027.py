"""Offline replay. Synthesized notice bodies are never accepted as source evidence."""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import calendar_sync as sync
import calendar_adapters as adapters
import calendar_ops as ops
import calendar_runtime as rt
import calendar_a50 as a50
import calendar_discovery as discovery
from test_calendar_automation import root_snapshot
from test_calendar_a50 import IDENTITY, SPEC, SG_URL

NOW=datetime(2026,12,31,17,tzinfo=ZoneInfo('Asia/Shanghai'))
CN=sync.SOURCES['CN_FUTURES']
NOTICES=CN['annualNotices']['2027']
ISSUERS={'SHFE':'上海期货交易所','INE':'上海国际能源交易中心','CZCE':'郑州商品交易所',
         'DCE':'大连商品交易所','GFEX':'广州期货交易所'}
RANGES=[(101,103,104,1231),(205,213,215,204),(403,405,406,402),(501,505,506,430),
        (609,609,610,608),(915,915,916,914),(1001,1007,1008,930)]


def body(venue):
    def label(n):
        d=date(2026 if n==1231 else 2027,n//100,n%100)
        return ('202 6年' if n==1231 else '')+f"{d.month}月{d.day}日（周{'一二三四五六日'[d.weekday()]}）"
    text=ISSUERS[venue]+'关于2027年部分节假日休市安排的通知 '+NOTICES[venue]['number']
    for idx,holiday,(first,last,resume,eve) in zip('一二三四五六七',sync.LABELS,RANGES):
        text+=('（'+idx+'）' if venue=='CZCE' else idx+'、')+holiday+'：'+label(first)
        if first!=last:text+='至'+label(last)
        text+='休市，'+label(resume)+'起照常开市。'
        if venue!='GFEX':text+=label(eve)+'晚上不进行夜盘交易。'
    return text.replace('9月15日','9月1 5日')


class FuturesYear(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name)
        self.before=root_snapshot(self.root)
        for path in ['calendars/sources.json',CN['reviewedFallback'],CN['reviewedByYear']['2027']]:
            (self.root/path).parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(ROOT/path,self.root/path)
        self.replies={v['url']:body(k) for k,v in NOTICES.items()}

    def replay(self,now=NOW):
        def fetch(url):
            if url in self.replies:return self.replies[url].encode()
            raise OSError('offline')
        with patch.dict(sync.SOURCES,{'CN_FUTURES':CN},clear=True):
            sync.sync(self.root,force=True,fetch=fetch,now=now)
        self.after=ops.snapshot(self.root)[1]
        return json.loads((self.root/'calendars/health.json').read_text())['calendars']['CN_FUTURES']

    def test_consensus_weekends_and_cross_year_nights(self):
        state=self.replay()
        self.assertEqual(['2027'],state['parsedYears'])
        self.assertEqual({v:'live' for v in ISSUERS},state['sourceModesByYear']['2027'])
        self.assertEqual([],state['missingVenuesByYear']['2027'])
        self.assertEqual('2026-12-31',state['nightSuspensionDates'][0])
        self.assertEqual(7,len(state['nightSuspensionDates']))
        year=self.after['data']['calendars']['CN_FUTURES']['years']['2027']
        self.assertEqual(29,len(year['holidays']))
        self.assertEqual(set(self.replies),set(year['sources']))
        diff=ops.impact(self.before,self.after,NOW.date())
        self.assertEqual(0,diff['historicalChangedDays'])
        self.assertEqual(0,diff['ledgerWrites'])
        self.assertEqual({'CN_FUTURES':365},diff['byCalendar'])
        self.assertEqual(243,sum(x['after']['kind']=='NORMAL' for x in diff['changes']))
        for day in ('01-01','01-31','02-14','05-08','09-26','10-09'):
            self.assertEqual('CLOSED',rt.day_rule(self.after,'CN_FUTURES','2027-'+day)['kind'])
        self.assertEqual('NORMAL',rt.day_rule(self.after,'CN_FUTURES','2027-01-04')['kind'])
        self.replies.clear()
        self.assertEqual(5,len(self.replay(NOW+timedelta(days=1))['cachedVenues']))

    def test_reviewed_three_do_not_fill_missing_venues(self):
        self.replies.clear()
        state=self.replay()
        self.assertEqual(['DCE','GFEX'],state['missingVenuesByYear']['2027'])
        self.assertEqual(['SHFE','INE','DCE','CZCE','GFEX'],state['reviewedFallbackVenues'])
        self.assertEqual(['2026'],state['venueValidation']['DCE']['reviewedYears'])
        self.assertEqual(self.before['revision'],self.after['revision'])
        ops.status(self.root,now=NOW)
        self.assertIn('DCE、GFEX',(self.root/'calendars/status.md').read_text())

    def test_fallback_requires_both_remaining_direct_sources(self):
        for key in ('SHFE','INE','CZCE'):del self.replies[NOTICES[key]['url']]
        self.replay(NOW+timedelta(days=4))
        for day in range(1,5):
            self.assertEqual('UNKNOWN',rt.day_rule(self.after,'CN_FUTURES',date(2027,1,day))['kind'])
        self.assertEqual('NORMAL',rt.day_rule(self.after,'CN_FUTURES','2027-01-05')['kind'])

    def test_changed_notice_blocks_cache_and_older_success(self):
        self.replies[CN['urls'][0]]=body('SHFE')
        self.replies[NOTICES['SHFE']['url']]='invalid'
        state=self.replay()
        self.assertEqual('held',state['venueValidation']['SHFE']['status'])
        self.assertEqual(self.before['revision'],self.after['revision'])

    def test_changed_night_issuer_day_or_reopen_rejected(self):
        url=NOTICES['CZCE']['url']
        for old,new in [('1175号','1176号'),('郑州商品交易所','别的交易所'),('周五','周六'),
                        ('1月4日（周一）','1月5日（周二）'),('（二）','（三）'),
                        ('2月4日（周四）','2月3日（周三）'),('晚上不进行夜盘交易','未说明')]:
            with self.subTest(old=old),self.assertRaises(ValueError):
                data,night=adapters.parse_venue_notice(CN,'CZCE',url,body('CZCE').replace(old,new,1))
                adapters.check_china_schedule('2027',data['2027'],night,'CZCE')

    def test_chinese_directory_binding_and_host(self):
        from calendar_automation import discover_documents
        rule=next(r for r in CN['venueDiscovery'] if r['venue']=='CZCE' and 'www.czce' in r['urls'][0])
        url=NOTICES['CZCE']['url']
        def find(u):
            return discover_documents(f'<a href="{u}">关于2027年部分节假日休市安排的通知</a>',
                                      rule['urls'][0],rule['documentPatterns'],label_pattern=rule['labelPattern'])
        self.assertEqual([url],find(url))
        for bad in (url+'?v=1',url.replace('www.czce.com.cn','example.net'),url.replace('https:','http:')):
            self.assertEqual([],find(bad))

    def test_reject_unexpected_gfex_nights(self):
        with self.assertRaisesRegex(ValueError,'unexpected_gfex'):
            adapters.parse_venue_notice(CN,'GFEX',NOTICES['GFEX']['url'],body('GFEX')+'晚上不进行夜盘交易。')

    def test_review_scope_and_hash(self):
        url=NOTICES['CZCE']['url']
        for when in [NOW-timedelta(days=1),NOW.replace(year=2028)]:
            with self.assertRaises(ValueError):adapters.reviewed_china_futures(self.root,CN,'CZCE',url,when)
        target=self.root/CN['reviewedByYear']['2027']
        target.write_bytes(target.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError,'digest_mismatch'):
            adapters.reviewed_china_futures(self.root,CN,'CZCE',url,NOW)

    def test_republished_notice_not_counted_as_host(self):
        other=next(iter(CN['crossPostedNotices']))
        self.replies[CN['venueDiscovery'][3]['urls'][0]]=f'<a href="{other}">2027年休市安排</a>'
        state=self.replay()
        self.assertNotIn(other,state['venueSourceUrls']['SHFE'])
        with self.assertRaisesRegex(ValueError,'cross_posted'):
            adapters.parse_venue_notice(CN,'SHFE',other,'上海国际能源交易中心发布关于2027年休市安排的公告'+body('INE'))

    def test_conflict_five_dates_or_missing_one(self):
        url=NOTICES['GFEX']['url']
        self.replies[url]=body('GFEX').replace('2月13日（周六）','2月12日（周五）')
        self.assertEqual('china_five_venue_holidays_conflict',self.replay()['reason'])
        self.assertEqual(self.before['revision'],self.after['revision'])
        del self.replies[url]
        self.replay(NOW+timedelta(days=16))
        self.assertEqual(self.before['revision'],self.after['revision'])


class Overseas(unittest.TestCase):
    def test_review_does_not_authorize_sina(self):
        spec=sync.SOURCES['A50_CFD']
        def read(at):
            return a50.load_reviewed_reference(ROOT,spec['reviewedHolidaySha256'],IDENTITY,SPEC,spec['urls'],SG_URL,at)
        ref,proof=read(NOW)
        self.assertEqual('2027-01-26',ref['end'])
        self.assertFalse(ref['providerScheduleVerified'])
        cal=rt.validate(rt.seed_path().read_bytes())['data']['calendars']['A50_CFD']
        year=a50.apply_reference(cal,ref,NOW.date())['2027']
        self.assertIn('2027-01-01',year['unknownDates'])
        self.assertIn('2027-01-27',year['unknownDates'])
        with self.assertRaisesRegex(ValueError,'expired'):read(NOW+timedelta(days=8))

    def test_active_preopen_still_fails_with_symbol_and_clock(self):
        for month,sunday in [(1,17),(2,14)]:
            start=date(2027,month,sunday)
            url=discovery.cme_query(start-timedelta(days=3),start+timedelta(days=5))
            trade=(start+timedelta(days=2)).isoformat()
            rows=[]
            for offset in range(-3,6):
                events={0:[('17:00','open')],1:[('12:00','preopen'),('17:00','open')]}.get(offset,[])
                rows.append(dict(groupCode='ES',eventDate=(start+timedelta(days=offset)).isoformat(),
                    events=[dict(eventTime=t,marketEventType=k,tradingDate=trade) for t,k in events]))
            product=dict(globex='ES',id=133,prodGroup='ES',foi='Futures',tradingHours=dict(schedules=rows))
            payload=dict(props=dict(hasEvents=True,total=6,pageTotal=1,pageNumber=1),products=[product]*6)
            with self.assertRaisesRegex(ValueError,'cme_preopen_during_trading') as caught:
                discovery.cme_product_windows(json.dumps(payload),[start],url)
            self.assertEqual('ES',caught.exception.transition['symbol'])
            self.assertTrue(caught.exception.transition['eventAtNY'].endswith('13:00:00-05:00'))
