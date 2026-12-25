"""Rollover replays are isolated from live publication, credentials and ledgers."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import calendar_adapters as adapters
import calendar_runtime as runtime
import calendar_sync as sync
import calendar_ops as ops
import calendar_a50 as a50
import calendar_rollover as rollover
from calendar_rollover import mainland_pair, xetra_final, paris_half_days
from calendar_watchdog import forward_gaps
from test_calendar_a50 import IDENTITY, SPEC, sg_html
from test_calendar_extended_adapters import table, fixture, cme
NOW=datetime(2026,12,12,10,tzinfo=ZoneInfo('Asia/Shanghai'))

def globex():
    rows=fixture('cme-globex-2026.json')['rows']
    # Official 2027 table, including the abbreviated cross-month and last row.
    values=['31 December 2026 – 3 January 2027','17- 19 January 2027','14 - 16 February 2027',
            '26 -28 March 2027','30 May - 1 June 2027','17 - 18 June 2027','4 - 6 July 2027',
            '5 - 7 September 2027','24 - 26 November 2027','24 - 26 December 2027',
            '31 December 2027 Markets Open']
    for row,value in zip(rows[1:],values):row[1]=value
    rows[-1][0]='New Year’s Eve'
    return cme()+'<h2>2027 CME Globex Trading Schedule</h2>'+table(rows)

class Rollover(unittest.TestCase):
    def test_paris_cac40_year_end_auction_and_future_only_publication(self):
        spec=sync.SOURCES['FR_EQ']
        url=rollover.PARIS_2026_XLSX
        self.assertEqual([url],spec['closingNotices']['2026'])
        html='Calendar of business days'+''.join(table(g) for g in fixture('euronext-paris.json')['tables'])
        # Never accept HTML error pages, substitute clocks or revised bytes
        # returned from the exchange's extensionless XLSX URL.
        with self.assertRaisesRegex(ValueError,'workbook_not_reviewed'):
            sync.source_text(b'Paris Equities close at 15:00 CET',url)
        raw=b'synthetic reviewed appendix'
        with patch.object(rollover,'PARIS_2026_SHA256',sync.hashlib.sha256(raw).hexdigest()):
            source={'status':'ok','sha256':rollover.PARIS_2026_SHA256,'text':sync.source_text(raw,url)}
            for day,remaining in [(23,['24','31']),(24,['31']),(25,['31']),(31,[])]:
                state={}
                candidates=sync.parse_euronext_paris(html)
                rollover.apply_europe('FR_EQ',candidates,{},spec,date(2026,12,day),lambda u:source,state)
                expected={'2026-12-'+d:{'halfDay':True,'closeMinute':840} for d in remaining}
                self.assertEqual(expected,candidates['2026']['overrides'])
                self.assertEqual({'2026-12-24':840,'2026-12-31':840},state['closingNoticeMinutes'])
                self.assertIn(url,state['verifiedSourceUrlsByYear']['2026'])
                self.assertIn('2026-12-25',candidates['2026']['holidays'])
                self.assertEqual({'2026-12-24','2026-12-31'}-set(expected),
                                 set(candidates['2026']['unknownDates']))
            state={}
            candidates=sync.parse_euronext_paris(html)
            rollover.apply_europe('FR_EQ',candidates,{},spec,date(2026,12,23),
                                  lambda u:{**source,'sha256':'0'*64},state)
            self.assertIn(url,state['closingNoticeFailures'])
            self.assertEqual({},candidates['2026']['overrides'])

    def test_unpublished_years_then_future_only_release_and_outage(self):
        original=runtime.validate((ROOT/'calendars/releases/990c56171f345762c8ca61cfede8ce6f8fd0b300263ba448d0ef16ebd38ab84a.json').read_bytes())
        spec=sync.SOURCES['A50_CFD']
        url=sync.SOURCES['CME_FUTURES']['urls'][0]
        mock={url:globex(),spec['urls'][0]:IDENTITY,spec['urls'][2]:SPEC}
        def fetch(u):
            if u not in mock:raise OSError('offline')
            return mock[u].encode()
        # This outage replay is dated December 12. A later review must not
        # authorize the historical run, even if the regional rows still agree.
        with tempfile.TemporaryDirectory() as td, patch.dict(spec, {
                'reviewedHolidaySha256':'2e5548867847ae5a47ccaa04434e3751414d0f75617b76e3c97c28e3afa05a84'}):
            root=Path(td)
            release='calendars/releases/'+original['revision']+'.json'
            (root/'calendars/releases').mkdir(parents=True)
            shutil.copy(ROOT/release,root/release)
            (root/'calendars/current.json').write_bytes(runtime.canonical({'schemaVersion':1,'sha256':original['revision'],'path':release}))
            shutil.copytree(ROOT/'calendars/a50-reviewed',root/'calendars/a50-reviewed')
            sync.sync(root,force=True,now=NOW,fetch=fetch)
            active=ops.snapshot(root)[1]
            self.assertEqual(0,ops.impact(original,active,NOW.date())['historicalChangedDays'])
            for key,d,kind in [('A50_CFD','2027-01-01','UNKNOWN'),('A50_CFD','2027-01-26','NORMAL'),
                    ('A50_CFD','2027-01-27','UNKNOWN'),('CME_FUTURES','2027-01-01','UNKNOWN'),
                    ('CME_FUTURES','2027-01-04','NORMAL'),('CN_EQ','2027-01-04','UNKNOWN'),
                    ('CN_FUTURES','2027-01-04','UNKNOWN'),('US_EQ','2027-01-04','NORMAL')]:
                self.assertEqual(kind,runtime.day_rule(active,key,d)['kind'],(key,d))
            scan=forward_gaps(active['data']['calendars']['CME_FUTURES'],NOW.date())
            self.assertEqual(4,len(scan['verifiedCmeGroupDates']))
            self.assertEqual(['2027-01-01','2027-01-02','2027-01-03'],scan['unresolvedDates'])
            # Mixed successful and failed groups used to overwrite the prior
            # health dictionary with None, aborting all remaining markets.
            mock[url]=globex()+' in U.S. Central Time unless otherwise stated'
            mock['https://www.cmegroup.com/test-windows']='test fixture'
            queries=[('https://www.cmegroup.com/test-windows',[date(2027,1,1)]),
                     ('https://www.cmegroup.com/test-unavailable',[date(2027,1,18)])]
            windows={k:[{'startMinute':0,'endMinute':1440,'tone':'CLOSED'}]
                     for k in ('EQUITY_INDEX','METALS_ENERGY')}
            with patch.object(sync,'cme_queries',return_value=queries), patch.object(
                    sync,'cme_product_windows',return_value={'2027-01-01':windows}):
                sync.sync(root,force=True,now=NOW,fetch=fetch)
            state=json.loads((root/'calendars/health.json').read_bytes())['calendars']['CME_FUTURES']
            self.assertIn('2027-01-18',state['failedProductWindows'])
            self.assertGreater(state['sourceFailureStreak'],0)
            active=ops.snapshot(root)[1]
            self.assertEqual(windows,active['data']['calendars']['CME_FUTURES']['years']['2027']['specialSessions']['2027-01-01'])
            mock.clear()
            sync.sync(root,force=True,now=NOW+timedelta(days=10),fetch=fetch)
            self.assertEqual(active['revision'],ops.snapshot(root)[1]['revision'])

    def test_globex_never_infers_a_short_clock_or_unmarked_single_day(self):
        page=globex()
        dates=adapters.parse_cme_affected_days(page)['2027']['unknownDates']
        self.assertTrue({'2027-05-30','2027-05-31','2027-06-01','2027-12-31'}<=set(dates))
        for bad in ('31 December 2027','31 December 2027 Closed','1 June 2027 Markets Open'):
            with self.assertRaises(ValueError):
                adapters.parse_cme_affected_days(page.replace('31 December 2027 Markets Open',bad))

    def test_china_secondary_notices_require_two_venues_same_year_no_conflict(self):
        urls=['https://www.sse.com.cn/a','https://www.szse.cn/b']
        text=fixture('shfe-2026.json')['text'].replace('2026年休市安排','2027年休市安排')
        # Synthetic test dates only, not a proposed exchange schedule.
        reply=lambda t:dict(status='ok',text=t)
        first=reply(text)
        self.assertIn('2027',mainland_pair(urls,[first,first],NOW.date(),{}))
        for second in [text.replace('2027年','2026年'),text.replace('1月3日','1月4日'),'<html/>']:
            with self.assertRaises(ValueError):mainland_pair(urls,[first,reply(second)],NOW.date(),{})

    def test_india_weekend_christmas_needs_explicit_equity_row(self):
        days=[date(2027,1,26)]+[date(2027,2,1)+timedelta(weeks=i) for i in range(12)]
        rows=[[str(i),'Republic Day' if i==1 else 'Holiday',d.strftime('%d-%b-%Y'),d.strftime('%A')] for i,d in enumerate(days,1)]
        page='Trading Holidays for 2027 - Equity Segment, Equity Derivative Segment'
        with self.assertRaises(ValueError):adapters.parse_bse(page+table(rows))
        rows.append(['1','Christmas','25-Dec-2027','Saturday'])
        self.assertNotIn('2027-12-25',adapters.parse_bse(page+table(rows))['2027']['holidays'])

    def test_only_product_specific_notices_can_supply_european_clocks(self):
        doc=('Final trading session on 30 December 2026 Wednesday, 30 December 2026 Central European Time (CET) '
             'MIC: XETR 2.00 p.m. Closing auction call no earlier than 2.05 p.m. For DAX®, MDAX® and SDAX® '
             'instruments, the subsequent Trade-at-Close period will end at 2.10 p.m.')
        self.assertEqual({'2026-12-30':850},xetra_final(doc,'2026'))
        with self.assertRaises(ValueError):xetra_final(doc.replace('XETR','XFRA'),'2026')
        sample='Euronext 24 and 31 December 2026 Paris Equity instruments will close at 13:30 CET'
        self.assertEqual(2,len(paris_half_days(sample,'2026')))
        with self.assertRaises(ValueError):paris_half_days(sample.replace('Paris','Dublin'),'2026')

    def test_uk_reference_does_not_import_foreign_clocks(self):
        raw=sg_html().replace('Upcoming Holidays All times listed are SGT.','trading hours on every market GMT BST')
        self.assertIn('中国A50指数',a50.normalize_uk_holiday_html(raw,NOW.date()))
        with self.assertRaises(ValueError):a50.normalize_uk_holiday_html(raw.replace('NO TRADING','CLOSE 1PM'),NOW.date())
