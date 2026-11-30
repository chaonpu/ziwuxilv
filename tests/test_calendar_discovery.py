"""Official discovery identities, complete event windows and year isolation."""
from datetime import date, timedelta
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import tempfile
from datetime import datetime,timezone

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from calendar_adapters import parse_b3_circular, apply_ice_appendix
from calendar_discovery import b3_listing,b3_notices,cme_product_windows,cme_queries,discovery_url_allowed
from calendar_sync import SOURCES
from calendar_runtime import CalendarUnavailable

FIX=ROOT/'tests/fixtures'
PDF=SOURCES['BR_EQ']['urls'][1]


def index(year, issued, ash, path):
    return (f'<input id="filters.palavraChave.value"><li class="accordion-navigation">'
            f'<div class="least-content">{issued:%m/%d/%y}</div><p class="primary-text">057-{issued.year}-VNC-Circular Letter</p>'
            f'<p class="secondary-text assunto-oficio">Public holidays calendar for {year} and B3’s working hours on '
            f'{ash:%B} {ash.day}, {year} (Ash Wednesday)</p><ul><li><a title="057-{issued.year}-VNC" '
            f'href="{path}">Download Document</a></li></ul></li>')


class DiscoveryTests(unittest.TestCase):
    def test_b3_index_binding_and_synthetic_next_year(self):
        ash=date(2028,3,1)
        issued=date(2027,11,17)
        path=PDF.removeprefix('https://www.b3.com.br').replace('057-2026','057-2027').replace('EM%202027','EM%202028')
        listing=index(2028,issued,ash,path)
        notice=b3_notices(listing,2028,date(2027,12,1))[0]
        self.assertTrue(discovery_url_allowed(notice[0]))
        self.assertTrue(discovery_url_allowed(b3_listing(2028)))
        base=(FIX/'b3-057-2026-en.txt').read_text()
        text=base.replace('2027','2028').replace('2026','2027').replace('February 10','March 1')
        text=text.replace('25 (Monday)','25 (Tuesday)').replace('9 (Friday) Constitutionalist','9 (Sunday) Constitutionalist')
        rows=['January – –','February','28 (Monday) Carnival','29 (Tuesday) Carnival',
              'March – –','April','14 (Friday) Good Friday','21 (Friday) Tiradentes',
              'May 1 (Monday) Labor Day','June 15 (Thursday) Corpus Christi','July – –','August – –',
              'September 7 (Thursday) Independence Day','October 12 (Thursday) Our Lady of Aparecida',
              'November','2 (Thursday) All Souls','15 (Wednesday) Republic','20 (Monday) Black Awareness',
              'December 25 (Monday) Christmas']
        a=text.index('January');b=text.index('B3 Listed\nThere will be no:')
        text=text[:a]+'\n'.join(rows)+'\n'+text[b:]
        rec=parse_b3_circular(text,'new-pdf',notice)
        self.assertEqual({'2028-03-01':{'openMinute':780,'closeMinute':1080}},rec['overrides'])
        for old,new in [('June 15 (Thursday)','June'),('1.1. B3 Listed','B3 OTC'),
                        ('November 17, 2027','November 16, 2027'),('March 1, 2028','March 2, 2028')]:
            with self.subTest(old=old),self.assertRaises(ValueError):parse_b3_circular(text.replace(old,new),'new',notice)
        for bad in (listing+listing,listing.replace(path,'https://example.com/d.pdf'),listing.replace('11/17/27','11/17/29')):
            with self.assertRaises(ValueError):b3_notices(bad,2028,date(2027,12,1))
        self.assertFalse(discovery_url_allowed(notice[0].replace('www.b3.com.br','wrong.example')))
        self.assertFalse(discovery_url_allowed(b3_listing(2028)+'&extra=1'))

    def test_cme_generated_summer_window_with_cross_day_and_no_closed_from_empty_response(self):
        days=['2028-07-04']
        candidates={'2028':{'unknownDates':days+['2028-12-25']}}
        (url,targets),=cme_queries(candidates,date(2028,6,28))
        self.assertTrue(discovery_url_allowed(url))
        self.assertFalse(discovery_url_allowed(url.replace('133,146','123,146')))
        ids={'YM':318,'NQ':146,'ES':133,'CL':425,'GC':437,'SI':458}
        products=[]
        for symbol,id_ in ids.items():
            rows=[]
            for i in range(7):
                d=date(2028,7,1)+timedelta(days=i)
                events=[]
                if d.day==3:events=[('2028-07-04','16:45','preopen'),('2028-07-04','17:00','open')]
                if d.day==4:events=[('2028-07-04','12:00','closed'),('2028-07-05','16:45','preopen'),('2028-07-05','17:00','open')]
                if d.day==5:events=[('2028-07-05','16:00','closed')]
                rows.append({'groupCode':symbol,'eventDate':d.isoformat(),'events':[
                    dict(tradingDate=td,eventTime=t,marketEventType=k) for td,t,k in events]})
            products.append(dict(globex=symbol,id=id_,prodGroup=symbol,foi='Futures',tradingHours={'schedules':rows}))
        data={'props':dict(hasEvents=True,total=6,pageTotal=1,pageNumber=1),'products':products}
        def parse(obj):return cme_product_windows(json.dumps(obj),targets,url)
        out=parse(data)[days[0]]['EQUITY_INDEX']
        self.assertEqual([(0,780,'OPEN'),(780,1080,'WAITING'),(1080,1440,'OPEN')],
                         [(r['startMinute'],r['endMinute'],r['tone']) for r in out])
        for kind in ('missing','wrong_trade','duplicate','all_empty','no_outer_anchor'):
            bad=copy.deepcopy(data)
            for product in bad['products']:
                rows=product['tradingHours']['schedules']
                if kind=='missing':rows.pop()
                if kind=='wrong_trade':rows[2]['events'][-1]['tradingDate']='2028-07-03'
                if kind=='duplicate':product['globex']='ES'
                if kind=='all_empty':
                    for r in rows:r['events']=[]
                if kind=='no_outer_anchor':rows[4]['events']=[]
            with self.subTest(kind=kind),self.assertRaises(ValueError):parse(bad)

    def test_sync_source_outage_and_conflicting_index_preserve_published_calendars(self):
        import calendar_sync as sync
        from test_calendar_extended_adapters import b3
        from calendar_ops import snapshot
        sha='bfbd30bc649286dec0a4a66e6ca7aa6e7f00484b9023299f9223082c8bf84ab2'
        pointer={'schemaVersion':1,'sha256':sha,'path':f'calendars/releases/{sha}.json'}
        raw=(ROOT/pointer['path']).read_bytes()
        spec=SOURCES['BR_EQ']
        listing=index(2027,date(2026,11,17),date(2027,2,10),PDF.removeprefix('https://www.b3.com.br'))
        def select(cal,state,now,force,**kw):
            return (kw['adapter']=='b3-equities-annual','test')
        for bad,status in [(None,'source_unavailable'),(listing+listing,'index_requires_review')]:
            def fetch(url):
                if url==spec['urls'][0]:return b3().encode()
                if url==b3_listing(2027) and bad:return bad.encode()
                raise OSError('source unavailable')
            with tempfile.TemporaryDirectory() as td,patch.object(sync,'should_check',select):
                root=Path(td)
                (root/pointer['path']).parent.mkdir(parents=True)
                (root/pointer['path']).write_bytes(raw)
                (root/'calendars/current.json').write_text(json.dumps(pointer))
                result=sync.sync(root,now=datetime(2026,12,1,tzinfo=timezone.utc),force=True,fetch=fetch)
                self.assertEqual([],result['changedCalendars'])
                self.assertEqual(raw,snapshot(root)[0])
                health=json.loads((root/'calendars/health.json').read_bytes())['calendars']['BR_EQ']
                self.assertEqual(status,health['circularDiscovery']['2027']['status'])

    def test_sync_checks_next_year_circular_even_when_html_has_advanced(self):
        import calendar_sync as sync
        from test_calendar_extended_adapters import b3
        from calendar_ops import snapshot
        sha='bfbd30bc649286dec0a4a66e6ca7aa6e7f00484b9023299f9223082c8bf84ab2'
        pointer=dict(schemaVersion=1,sha256=sha,path=f'calendars/releases/{sha}.json')
        raw=(ROOT/pointer['path']).read_bytes()
        seen=[]
        def fetch(url):
            seen.append(url)
            if url==SOURCES['BR_EQ']['urls'][0]:return b3().replace('2026','2028').encode()
            if url==b3_listing(2028):
                path=PDF.removeprefix('https://www.b3.com.br').replace('057-2026','057-2027')
                item=index(2028,date(2027,11,17),date(2028,3,1),path)
                return (item+item).encode()
            raise OSError('unavailable')
        def select(cal,state,now,force,**kw):return kw['adapter']=='b3-equities-annual','test'
        with tempfile.TemporaryDirectory() as td,patch.object(sync,'should_check',select):
            root=Path(td)
            (root/pointer['path']).parent.mkdir(parents=True)
            (root/pointer['path']).write_bytes(raw)
            (root/'calendars/current.json').write_text(json.dumps(pointer))
            sync.sync(root,now=datetime(2027,12,1,tzinfo=timezone.utc),force=True,fetch=fetch)
            self.assertIn(b3_listing(2028),seen)
            self.assertEqual(raw,snapshot(root)[0])
            health=json.loads((root/'calendars/health.json').read_bytes())['calendars']['BR_EQ']
            self.assertEqual('b3_index_same_year_conflict',health['circularDiscovery']['2028']['reason'])

    def test_ice_new_pdf_year_and_ambiguous_columns(self):
        source=(FIX/'ice-brent-december-2026.txt').read_text().split('New Year Holidays\n')[1]
        source=source.replace('2026','2037')
        r={'unknownDates':['2037-12-24','2037-12-28','2037-12-31'],
           'holidays':{'2037-12-25':'closed'},'overrides':{}}
        fresh=copy.deepcopy(r)
        apply_ice_appendix(fresh,source,'2037')
        self.assertEqual(1140,fresh['overrides']['2037-12-24']['closeMinute'])
        for bad in (source.replace('Trading ceases','Settlement'),source.replace('Thursday 31','Wednesday 31'),
                    source.replace('Brent Futures and Options','Brent Futures and Options\nBrent Futures and Options'),
                    source.replace('UK Emissions Contracts','Brent Futures and Options')):
            with self.assertRaises(CalendarUnavailable):apply_ice_appendix(copy.deepcopy(r),bad,'2037')
